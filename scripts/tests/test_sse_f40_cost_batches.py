import pytest

from calibrate_open5m_f40_stages import small_cost_task_batches


def task(index,**values):
    return ('stock-file',dict(code=str(index),orders=100,episodes=10,bytes=1000,**values))


def test_small_cost_batches_preserve_every_task_and_the_expensive_boundaries():
    inputs=[task(i) for i in range(40)]
    inputs.insert(12,('large',dict(orders=1_000_000,episodes=10,bytes=10)))
    inputs.insert(30,('unbounded',dict(orders=2,bytes=10)))
    batches=list(small_cost_task_batches(inputs))
    assert [item for batch in batches for item in batch]==inputs
    for batch in batches:
        if batch[0][0] in ('large','unbounded'):
            assert len(batch)==1
        else:
            assert len(batch)<=32
            assert sum(row['orders']*row['episodes'] for _,row in batch)<=1_000_000
            assert sum(row['episodes'] for _,row in batch)<=4096


@pytest.mark.parametrize('field,value',[('orders',None),('episodes',-1),('bytes','1000')])
def test_unbounded_cost_metadata_is_a_single_task(field,value):
    value_task=('file',dict(orders=100,episodes=10,bytes=1000)|{field:value})
    assert list(small_cost_task_batches([value_task]))==[(value_task,)]
