import pathlib,json,hashlib,subprocess,datetime,os
out=pathlib.Path('/home/wangly/hdd-store/outputs/sirui/cleanup-archives/terminal-601d-20261012T0157Z')
repo=pathlib.Path('/home/wangly/src/sirui-quant-research')
run=pathlib.Path('/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z')
def sha(p):
 h=hashlib.sha256()
 with pathlib.Path(p).open('rb') as f:
  for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
 return h.hexdigest()
for ptr,target in [('benchmark-tests-guard.path','benchmark-tests-guard.json'),('benchmark-plan-guard.path','benchmark-plan-guard.json'),('benchmark-apply-guard.path','benchmark-apply-guard.json'),('restore-check-guard.path','restore-check-guard.json')]:
 p=pathlib.Path((out/ptr).read_text().strip()); d=json.loads(p.read_text()); assert d['exit_code']==0,(ptr,d['exit_code']); (out/target).write_bytes(p.read_bytes())
seal=json.loads((run/'SEALED.json').read_text());manifest=pathlib.Path(seal['manifest_path'])
assert sha(manifest)==seal['manifest_sha256']=='75b491a12d8cc5292647081fd0e89b585c0904be08da0c4641e82e7d6f15633d'
assert sha(run/'SEALED.json')=='783289276023960a4340d9f584592fb57d5fc063f4d41b45010137afbd9a41a2'
assert sha(run/'calibration/runtime_parameters_v2.json')==seal['runtime_parameters_file_sha256']=='b9571e893fe92a514731dcfbd73c2ac9a976391122b62a63777d59959fcd5461'
for root,check in [(run,manifest),(out,out/'SHA256SUMS')]:
 proc=subprocess.run(['sha256sum','--check',str(check)],cwd=root,text=True,capture_output=True)
 assert proc.returncode==0,proc.stderr+proc.stdout[-2000:]
 print('checksum-pass',str(root),len(proc.stdout.splitlines()),flush=True)
summary=json.loads((out/'summary.json').read_text());assert all(not os.path.lexists(p) for p in summary['deleted_roots'])
empty=json.loads((out/'empty-scope-audit.json').read_text());assert all(not os.path.lexists(x['path']) for x in empty)
bench=json.loads((out/'benchmarks-deletion-receipt.json').read_text());removed=bench['deletions'];assert len(removed)==16
assert all(x['removed'] and not os.path.lexists(x['target']['path']) for x in removed)
entry=pathlib.Path('/home/wangly/hdd-store/outputs/sirui/formal-results/structural-parameters-grouped-v1');assert entry.is_symlink() and entry.resolve()==run
frozen={}
for name,p,expected in [('kernel_table_manifest','/home/wangly/hdd-store/outputs/sirui/published/grouped-kernel-parameter-table/full-601d-b1e88253-20261010T0145Z/table/manifest.json','ee9d01e99e606e946c00f28e7bceef98a4efcee300ccfd3367310017b512d6f7'),('r19_runtime','/home/wangly/hdd-store/outputs/sirui/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/runtime_parameters.json','d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc')]:
 frozen[name]=sha(p);assert frozen[name]==expected
revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip();status=subprocess.check_output(['git','status','--porcelain=v1','--untracked-files=all'],cwd=repo,text=True);branch=subprocess.check_output(['git','branch','--show-current'],cwd=repo,text=True).strip();assert not status and branch=='main'
quota=subprocess.run(['quota','-w'],text=True,capture_output=True);df=subprocess.run(['df','-B1','/tmp','/','/home/wangly/hdd-store'],text=True,capture_output=True)
d={'verified_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'formal_seal_files_verified':seal['file_count'],'cleanup_restore_files_verified':len((out/'SHA256SUMS').read_text().splitlines()),'formal_target':str(run),'formal_seal_sha256':sha(run/'SEALED.json'),'formal_manifest_sha256':sha(manifest),'runtime_sha256':seal['runtime_parameters_file_sha256'],'business_revision':seal['business_revision'],'frozen_input_sha256':frozen,'all_hot_targets_absent':True,'hot_roots_removed':len(summary['deleted_roots']),'all_empty_roots_absent':True,'empty_roots_removed':len(empty),'all_benchmark_targets_absent':True,'benchmark_files_removed':len(removed),'server_revision':revision,'server_branch':branch,'server_clean':True,'quota_stdout':quota.stdout,'quota_stderr':quota.stderr,'df_stdout':df.stdout}
(out/'final-verification.json').write_text(json.dumps(d,indent=2)+'\n');print(json.dumps(d),flush=True)
