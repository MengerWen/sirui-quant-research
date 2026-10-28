"""F40 编码无关的科学位比较及文件来源绑定。"""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import tempfile
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq


def assert_table_bits(left,right):
    if not left.schema.equals(right.schema,check_metadata=True) or len(left)!=len(right):
        raise ValueError('F40 decoded schema, metadata or row count differs')
    for name in left.column_names:
        a,b=left[name].combine_chunks(),right[name].combine_chunks()
        if not a.is_null().equals(b.is_null()):raise ValueError('F40 null mask differs: '+name)
        if pa.types.is_floating(a.type):
            valid=np.asarray(a.is_valid())
            if a.to_numpy(zero_copy_only=False)[valid].tobytes()!=b.to_numpy(zero_copy_only=False)[valid].tobytes():
                raise ValueError('F40 floating bits differ: '+name)
        elif not a.equals(b):raise ValueError('F40 decoded values differ: '+name)


def compare_fact_sources(publication,receipts,sources,hot):
    from algobench.formal_f40_stages import local_f40_sources
    from benchmark_sse_h2_h3_speed import same_bits
    def identities(source):
        return [{k:v for k,v in row.items() if k not in ('bytes','sha256')} for row in source['sources']]
    if not same_bits(identities(sources[0]),identities(sources[1])):
        raise ValueError('F40 fact schema, counts or stock identities differ')
    for receipt in receipts:
        for key in ('f40_sources','f40_archive'):
            ref=receipt['artifacts'][key]
            if publication.readback_sha256(ref['path'])!=ref['sha256']:
                raise ValueError('F40 fact artifact readback differs: '+key)
    if same_bits(sources[0]['sources'],sources[1]['sources']) and sources[0]['archive']['sha256']==sources[1]['archive']['sha256']:
        return dict(method='identical_archive_bytes',stocks=len(sources[0]['sources']))
    previous=os.environ.get('SIRUI_F40_TEMP_ROOT')
    try:
        with tempfile.TemporaryDirectory(prefix='f40-fact-bits-',dir=hot) as temporary,ExitStack() as stack:
            os.environ['SIRUI_F40_TEMP_ROOT']=temporary
            folders=[]
            for receipt,source in zip(receipts,sources):
                manifest=Path(receipt['artifacts']['f40_archive']['path']).parent/'f40_sources.json'
                if not same_bits(publication.read_json(manifest),source):
                    raise ValueError('F40 archive manifest differs from its bound control copy')
                folders.append(stack.enter_context(local_f40_sources(manifest,source)))
            for left,right in zip(sources[0]['sources'],sources[1]['sources']):
                assert_table_bits(pq.ParquetFile(folders[0]/left['file']).read(use_threads=False),
                    pq.ParquetFile(folders[1]/right['file']).read(use_threads=False))
    finally:
        if previous is None:os.environ.pop('SIRUI_F40_TEMP_ROOT',None)
        else:os.environ['SIRUI_F40_TEMP_ROOT']=previous
    return dict(method='decoded_arrow_scientific_bits',stocks=len(sources[0]['sources']))


def validate_stage_binding(receipt,source):
    from calibrate_open5m_f40_stages import _canonical
    facts={key:source[key] for key in ('date','universe_hash','sources','no_evidence_codes')}
    if source.get('data_source_gaps'):facts['data_source_gaps']=source['data_source_gaps']
    if source.get('calibration_identity') is not None:facts['calibration_identity']=source['calibration_identity']
    if hashlib.sha256(_canonical(facts)).hexdigest()!=receipt['facts_sha256']:
        raise ValueError('F40 stage receipt is not bound to its verified facts')
    identity={key:receipt[key] for key in ('schema_version','stage','facts_sha256','parameters')}
    if hashlib.sha256(_canonical(identity)).hexdigest()!=receipt['identity_sha256']:
        raise ValueError('F40 stage identity checksum differs')
