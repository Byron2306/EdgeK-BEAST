#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
sha256sum -c SOURCE.sha256
mkdir -p evidence
lscpu > evidence/cpu.txt
gcc --version > evidence/compiler.txt
gcc -O3 -Wall -Wextra -Werror bitmap.c -o bitmap
objdump -d bitmap > evidence/disassembly.txt
./bitmap "${1:-16777216}" > evidence/trials.csv 2> evidence/status.txt
cat evidence/status.txt
python3 - <<'PY'
import csv,statistics,collections
rows=list(csv.DictReader(open('evidence/trials.csv'))); groups=collections.defaultdict(list)
for r in rows: groups[(r['positions'],r['density'],r['lane'])].append(int(r['query_ns']))
print('VERIFIED_ROWS=',len(rows))
for k,v in groups.items(): print(*k,'median_ns=',statistics.median(v))
PY
