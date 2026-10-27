"""文件入口保留 Arrow dtype 和显式边界审阅状态。"""
import json
import sys

import pyarrow as pa
import pyarrow.ipc as ipc
import pyarrow.parquet as pq
import pytest

import compare_factor_tolerance as cli


@pytest.mark.parametrize('format', ['parquet', 'file', 'stream'])
def test_file_reader_preserves_schema_null_and_large_ids(tmp_path, format):
    table = pa.table(dict(id=pa.array([2**63+1, None], type=pa.uint64()), score=[.5, float('nan')]))
    path = tmp_path / ('test.parquet' if format == 'parquet' else 'test.arrow')
    if format == 'parquet':
        pq.write_table(table, path)
    else:
        with path.open('wb') as sink:
            with (ipc.new_file if format == 'file' else ipc.new_stream)(sink, table.schema) as writer:
                writer.write_table(table)
    assert cli.table_tolerance_comparison(table, cli.read_table(path))['passed']


def test_cli_writes_complete_review_report_and_does_not_overwrite(tmp_path, monkeypatch):
    paths = [tmp_path / name for name in ('left.parquet', 'right.parquet')]
    for path, value in zip(paths, (7, 8)):
        pq.write_table(pa.table(dict(id=[value])), path)
    boundaries, output = tmp_path / 'boundaries.json', tmp_path / 'result.json'
    boundaries.write_text(json.dumps([dict(column='id', row=0, kind='tie', left_value=1.,
        left_boundary=1., right_value=1., right_boundary=1., median_nonzero=1.)]))
    monkeypatch.setattr(sys, 'argv', ['compare', '--left', str(paths[0]), '--right', str(paths[1]),
        '--output', str(output), '--boundaries', str(boundaries)])
    assert cli.main() == 2
    assert json.loads(output.read_text())['status'] == 'review_required'
    with pytest.raises(FileExistsError):
        cli.main()
