"""研究用主动簇闭合与确定零证书；默认观察资格由正式引擎保持。"""
from dataclasses import dataclass
import math

import numpy as np
import pandas as pd


METHOD='public-cluster-observation-certificate-v1'


@dataclass(frozen=True)
class ClusterObservationSource:
    source_sha256: str
    clock_identity: str
    stream_complete: bool
    sequence_order_proven: bool
    time_order_proven: bool
    initial_mechanism_proven: bool
    last_channel_seq: int
    last_observed_ts: pd.Timestamp
    lifecycle_child_mode: str

    def __post_init__(self):
        if (len(self.source_sha256)!=64 or any(c not in '0123456789abcdef' for c in self.source_sha256)
                or not self.clock_identity or self.last_channel_seq<0
                or not isinstance(self.last_channel_seq,(int,np.integer))):
            raise ValueError('cluster observation requires explicit source and clock identities')
        for name in ('stream_complete','sequence_order_proven','time_order_proven','initial_mechanism_proven'):
            if type(getattr(self,name)) is not bool:
                raise TypeError('cluster observation evidence flags must be booleans')


def cluster_observation_certificates(artifact,lifecycle,*,initial_complete,source,
        cutoff,wall_horizon_seconds,event_horizon):
    """证明截至 cutoff 的确定零或完整簇；AND 连接的一道门耗尽即可断开。"""
    cutoff=pd.Timestamp(cutoff)
    if (not math.isfinite(wall_horizon_seconds) or wall_horizon_seconds<=0
            or not math.isfinite(event_horizon) or event_horizon<=0):
        raise ValueError('cluster observation requires positive finite horizons')
    ids=pd.Index(lifecycle.order_id.to_numpy(np.int64),name='order_id')
    if ids.has_duplicates or not pd.api.types.is_integer_dtype(lifecycle.order_id):
        raise ValueError('cluster certificates require unique integer order identities')
    complete=initial_complete.reindex(ids)
    if complete.isna().any():
        raise ValueError('cluster initial completeness inventory differs from lifecycle')
    initial=lifecycle.visible_initial_quantity.to_numpy(np.int64)
    displayed=lifecycle.visible_has_add.to_numpy(bool)
    if (initial<0).any(): raise ValueError('invalid public initial execution quantity')
    states=np.full(len(ids),'unknown',dtype=object)
    reasons=np.full(len(ids),'right_open',dtype=object)
    nodes=artifact.nodes
    if not nodes.empty and (source.last_channel_seq<int(nodes.aggressive_last_seq.max())):
        raise ValueError('cluster node exceeds the certified channel watermark')
    positions=ids.get_indexer(nodes.order_id)
    if np.any(positions<0): raise ValueError('cluster node is outside the lifecycle population')
    if not nodes.empty and (pd.to_datetime(nodes.aggressive_last_ts).ge(cutoff).any()
            or pd.to_datetime(nodes.aggressive_first_ts).ge(cutoff).any()):
        raise ValueError('cluster certificates cannot consume facts at or beyond the cutoff')
    active=np.zeros(len(ids),bool);active[positions]=True
    if source.lifecycle_child_mode!='materialized':
        reasons[:]='unmaterialized_execution_facts'
    elif not source.sequence_order_proven:
        reasons[:]='unproven_source_order'
    elif not source.stream_complete:
        reasons[:]='incomplete_channel_axis'
    elif pd.isna(source.last_observed_ts) or pd.Timestamp(source.last_observed_ts)>=cutoff:
        reasons[:]='unavailable_cutoff_watermark'
    elif not source.initial_mechanism_proven:
        reasons[:]='unproven_initial_execution_mechanism'
    else:
        completed=complete.to_numpy(bool)
        if np.any(completed & (initial>0) & ~active):
            raise ValueError('complete positive initial execution has no formal aggressive node')
        if len(nodes) and np.any(completed[positions] &
                (nodes.aggressive_traded_qty.to_numpy(float)!=initial[positions])):
            raise ValueError('formal node executions differ from complete initial public quantity')
        zero=completed & displayed & (initial==0) & ~active
        states[zero]='zero'; reasons[zero]='completed_resting_initial_zero'
        reasons[~completed]='initial_execution_incomplete'
        by_side={side:group.sort_values(['aggressive_first_seq','order_id'],kind='stable')
            for side,group in nodes.groupby('side',sort=False)}
        by_cluster=dict(tuple(nodes.groupby('cluster_id',sort=False)))
        successor={}
        for group in by_side.values():
            values=list(group.itertuples(index=False))
            for old,new in zip(values,values[1:]):
                if old.cluster_id!=new.cluster_id:
                    successor[str(old.cluster_id)]=new
        for cluster in artifact.clusters.itertuples(index=False):
            member_positions=ids.get_indexer(cluster.order_ids)
            if np.any(member_positions<0): raise ValueError('cluster membership references unknown orders')
            if not completed[member_positions].all():
                reasons[member_positions]='member_initial_execution_incomplete'
                continue
            members=by_cluster[cluster.cluster_id].sort_values(['aggressive_first_seq','order_id'],kind='stable')
            last=members.iloc[-1]
            # 连接锚点是最后节点的首笔主动成交，统计末端另行保持完整。
            wall=max((cutoff-pd.Timestamp(last.aggressive_first_ts)).total_seconds(),0.)
            events=max(source.last_channel_seq-int(last.aggressive_first_seq),0)
            reason=None
            next_node=successor.get(str(cluster.cluster_id))
            if next_node is not None:
                gap_wall=max((pd.Timestamp(next_node.aggressive_first_ts)-pd.Timestamp(last.aggressive_first_ts)).total_seconds(),0.)
                gap_event=max(int(next_node.aggressive_first_seq)-int(last.aggressive_first_seq)-1,0)
                if gap_wall>wall_horizon_seconds or gap_event>event_horizon:
                    reason='next_same_side_node_break'
                else:
                    raise ValueError('cluster boundary has no disconnected same-side edge')
            if reason is None and source.time_order_proven and wall>wall_horizon_seconds:
                reason='wall_gate_exhausted'
            if reason is None and events>event_horizon:
                reason='event_gate_exhausted'
            if reason is not None:
                states[member_positions]='closed';reasons[member_positions]=reason
    result=pd.DataFrame(dict(order_id=ids.to_numpy(),state=states,reason=reasons,
        initial_execution_complete=complete.to_numpy(bool),
        proof_endpoint_seq=np.where(states!='unknown',source.last_channel_seq,-1),
        proof_endpoint_ts=pd.to_datetime(np.where(states!='unknown',pd.Timestamp(source.last_observed_ts).to_datetime64(),np.datetime64('NaT'))),
        cutoff=cutoff))
    result.attrs.update(method=METHOD,source_sha256=source.source_sha256,
        clock_identity=source.clock_identity,default_observation_rule_changed=False)
    return result
