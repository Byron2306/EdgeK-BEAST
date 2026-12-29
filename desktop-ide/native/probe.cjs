// Record actual workstation tooling at launch for the gateway's read-only capability route.
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { IdeCompatibilityHost } = require('../ide-compatibility-host');
const root = path.resolve(__dirname, '../..');
const result = new IdeCompatibilityHost(root).discover(root);
const gpu = spawnSync('nvidia-smi', ['--query-gpu=name,memory.total,memory.free',
  '--format=csv,noheader,nounits'], { encoding: 'utf8', timeout: 3000 });
result.gpus = gpu.status === 0 ? gpu.stdout.trim().split('\n').flatMap(line => {
  const match = line.match(/^(.+),\s*(\d+),\s*(\d+)$/);
  return match ? [{ name: match[1], total_mib: Number(match[2]), free_mib: Number(match[3]) }] : [];
}) : [];
result.source = 'workstation_launch_probe';
result.probedAt = result.updatedAt;
process.stdout.write(JSON.stringify(result));
