#!/usr/bin/env node
'use strict';

const { spawnSync } = require('node:child_process');
const { existsSync, readFileSync } = require('node:fs');
const { dirname, join, resolve } = require('node:path');

const DESKTOP = resolve(dirname(join('', '.')));
const packageJson = JSON.parse(readFileSync(join(DESKTOP, 'package.json'), 'utf-8'));
const tsconfig = JSON.parse(readFileSync(join(DESKTOP, 'tsconfig.json'), 'utf-8'));

const budgetMs = Number(process.env.TYPECHECK_BUDGET_MS || 1000);
const failures = [];

const dependency = packageJson.devDependencies?.['@typescript/native-preview'];
if (!dependency) {
  failures.push('@typescript/native-preview is missing from devDependencies');
}

const include = Array.isArray(tsconfig.include) ? tsconfig.include : [];
for (const required of ['main/**/*', 'scripts/**/*', 'src/**/*']) {
  if (!include.includes(required)) {
    failures.push(`tsconfig include is missing ${required}`);
  }
}

const binary = join(DESKTOP, 'node_modules', '.bin', process.platform === 'win32' ? 'tsgo.cmd' : 'tsgo');
if (!existsSync(binary)) {
  failures.push(`tsgo binary not found at ${binary}`);
}

let durationMs = 0;
let compilerOutput = '';
let compilerStatus = 1;

if (failures.length === 0) {
  const started = process.hrtime.bigint();
  const result = spawnSync(binary, ['--noEmit', '-p', 'tsconfig.json', '--pretty', 'false'], {
    cwd: DESKTOP,
    encoding: 'utf8',
    timeout: Number(process.env.TYPECHECK_TIMEOUT_MS || 120000),
  });
  durationMs = Number(process.hrtime.bigint() - started) / 1_000_000;
  compilerStatus = result.status ?? 1;
  compilerOutput = `${result.stdout || ''}${result.stderr || ''}`.trim();

  if (result.error) {
    failures.push(`tsgo failed to run: ${result.error.message}`);
  } else if (compilerStatus !== 0) {
    const first = compilerOutput.split('\n').filter(Boolean).slice(0, 5).join(' | ');
    failures.push(`tsgo reported type errors: ${first}`);
  }
  if (durationMs >= budgetMs) {
    failures.push(`type check took ${durationMs.toFixed(0)}ms, budget is ${budgetMs}ms`);
  }
}

const report = {
  ok: failures.length === 0,
  compiler: '@typescript/native-preview',
  dependency: dependency || null,
  include,
  durationMs: Math.round(durationMs * 10) / 10,
  budgetMs,
  typeErrors: compilerStatus === 0 ? 0 : compilerOutput.split('\n').filter((line) => line.includes('error TS')).length,
  failures,
};

process.stdout.write(JSON.stringify(report) + '\n');
if (report.ok) {
  process.stderr.write(`TypeScript Native: PASS (${durationMs.toFixed(0)}ms, budget ${budgetMs}ms, 0 type errors)\n`);
} else {
  process.stderr.write(`TypeScript Native: FAIL\n - ${failures.join('\n - ')}\n`);
}
process.exit(report.ok ? 0 : 1);
