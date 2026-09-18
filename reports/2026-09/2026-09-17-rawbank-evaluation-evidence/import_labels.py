"""Import sealed, hash-identified label shards without changing the source server."""
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

WORK = Path(__file__).resolve().parent
INVENTORY = Path(r'D:\MG\！Internship\BUILD\汇报\content\assets\depth-match-2026-09-07\evidence\labels\label_inventory.json')
inventory = json.loads(INVENTORY.read_bytes())
target = WORK / 'labels.zip'
script = '''import hashlib, json, sys, zipfile
from pathlib import Path
rows = json.loads(%r)
with zipfile.ZipFile(sys.stdout.buffer, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
    for i, row in enumerate(rows):
        data = Path(row['source']).read_bytes()
        assert hashlib.sha256(data).hexdigest() == row['source_hash'], row['date']
        archive.writestr(row['target_path'], data)
        if i %% 50 == 0: print('labels', i+1, file=sys.stderr, flush=True)
''' % json.dumps(inventory['days'])
with target.open('xb') as output:
    result = subprocess.run(['ssh', 'sirui-server-wangly', 'python3 -'], input=script.encode(), stdout=output, stderr=subprocess.PIPE, timeout=600)
print(result.stderr.decode())
if result.returncode: raise RuntimeError('label import failed')
with zipfile.ZipFile(target) as archive:
    assert len(archive.namelist()) == 601
    for row in inventory['days']:
        assert hashlib.sha256(archive.read(row['target_path'])).hexdigest() == row['source_hash']
(WORK / 'label_inventory.json').write_bytes(INVENTORY.read_bytes())
(WORK / '_IMPORT_VERIFIED.json').write_text(json.dumps({'passed':True,'shards':601,'zip_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'inventory_sha256':hashlib.sha256(INVENTORY.read_bytes()).hexdigest()},indent=2))
print('Verified 601 label shards:', target.stat().st_size)
