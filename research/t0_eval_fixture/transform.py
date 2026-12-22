"""从正式原始列清单生成可追溯的变换。矩阵的行是股票日。"""
from __future__ import annotations

from functools import lru_cache
import re

import numpy as np

SIDES = ("buy", "sell")
KS = (180, 140, 112, 96, 80, 64)


@lru_cache
def manifest(exchange):
    if exchange == "XSHE":
        from algobench.formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
        doc = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    elif exchange == "XSHG":
        from algobench.formal_sse_production import production_manifest
        doc = production_manifest()
    else:
        raise ValueError("未知市场")
    rows = doc["features"]
    n = 344 if exchange == "XSHE" else 340
    if [r["index"] for r in rows] != list(range(n)) or len(set(r["model_column"] for r in rows)) != n:
        raise ValueError("清单索引或维度错误")
    return doc


def member_groups(exchange):
    if exchange == "XSHG":
        from algobench.sse_visible_v3 import union_inventory
        return union_inventory()
    if exchange != "XSHE":
        raise ValueError("未知市场")
    from algobench.formal_consensus import FORMAL_FAMILY_GROUPS
    return {family: tuple(m for group in groups for m in group.members)
            for family, groups in FORMAL_FAMILY_GROUPS.items()}


def order_consensus(scores, exchange, observable=None):
    """逐单重放嵌套最大值。显式保留四族身份及可观测性。"""
    from algobench.formal_proxy_bank import build_mechanism_evidence
    members = [m for group in member_groups(exchange).values() for m in group]
    ids = np.arange(len(scores[members[0]]))
    if not len(ids):
        raise ValueError("空订单轴")
    return build_mechanism_evidence(ids, scores, scorer_observable=observable,
                                    raw_member_contract=True, union_a=exchange == "XSHG")


def recover(attention, products):
    """两侧共用一个 z，选绝对值较大的分母，再用双方支撑交叉验证。"""
    a = np.asarray(attention, dtype=np.float64)
    p = np.asarray(products, dtype=np.float64)
    if a.ndim != 2 or a.shape[1] != 2 or p.shape != (len(a), 6, 2):
        raise ValueError("需要双侧 F54 和六对乘积")
    if np.isinf(a).any() or np.isinf(p).any() or np.any((a < 0) | (a > 1+1e-12)):
        raise ValueError("必须输入原始投影，不能用缩放后的分数")
    den = np.broadcast_to(a[:, None, :], p.shape)
    observed = np.isfinite(p)
    if np.any(observed & ~np.isfinite(den)) or np.any(observed & (den == 0) & (p != 0)):
        raise ValueError("乘积缺少有效支撑")
    good = observed & (den != 0)
    choice = np.argmax(np.where(good, np.abs(den), -1.), axis=2)[..., None]
    supported = good.any(axis=2)
    z = np.full(supported.shape, np.nan)
    np.divide(np.take_along_axis(p, choice, 2)[..., 0],
              np.take_along_axis(den, choice, 2)[..., 0], out=z, where=supported)
    if not np.isfinite(z[supported]).all():
        raise ValueError("反解溢出")
    recon = np.where(den == 0, 0., den*z[..., None])
    error = np.abs(recon[good] - p[good])
    if not np.allclose(recon[good], p[good], rtol=2e-12, atol=2e-15):
        raise ValueError("两侧乘积不相容，核对未缩放面板和清单")
    return z, dict(max_abs_error=float(error.max(initial=0.)), nonzero=int(good.sum()),
                   double_support=int(good.all(axis=2).sum()), unidentified=int((~supported).sum()),
                   by_state=supported.sum(axis=0).tolist())


@lru_cache
def basis(n):
    """第一列为归一化常量，第二列取长减短，第三列取两端对中间，补齐其余正交方向。"""
    if n < 2:
        raise ValueError("至少需要两个尺度")
    eye = np.eye(n)
    vectors = [np.ones(n), eye[-1]-eye[0]]
    if n > 2:
        vectors.append(eye[0]+eye[-1]-2/n)
    vectors.extend(eye[1:-2])
    cols = []
    for v in vectors:
        for u in cols:
            v = v - u*(u @ v)
        cols.append(v/np.linalg.norm(v))
    b = np.column_stack(cols)
    if b.shape != (n, n) or not np.allclose(b.T@b, eye, atol=1e-13):
        raise ValueError("正交基不满秩")
    b.setflags(write=False)
    return b


def _clusters(rows):
    """撤单按周期和核宽分轴，深度按相邻机制成对，不能把全部列挤成三列。"""
    for side in SIDES:
        filtered = [(r["index"], r["original_column"]) for r in rows if r["direction"] == side]
        for num in range(1, 8):
            items = [(int(re.search(r"period_(\d+)", name)[1]),
                      int(re.search(r"kernel_(?:heat|sharp)_(\d+)", name)[1]), i)
                     for i, name in filtered if name.startswith(f"cph{num:02d}_")]
            items.sort()
            if len(items) != (4 if num <= 5 else 2):
                raise ValueError("撤单周期组不完整")
            b = np.kron(basis(2), basis(2)) if len(items) == 4 else basis(2)
            labels = ["Level", "Width", "Period", "Interaction"] if len(items) == 4 else ["Level", "Slope"]
            yield f"cph{num}_{side}", [x[-1] for x in items], b, labels
        for i in range(1, 13, 2):
            ids = [idx for idx, name in filtered if name.startswith((f"dm{i:02d}_", f"dm{i+1:02d}_"))]
            if not ids and i == 3:
                continue
            if len(ids) != 2:
                raise ValueError("深度组不完整")
            yield f"depth{i}_{side}", ids, basis(2), ["Level", "Slope"]
        for label, prefixes in [
            ("fast_cancel", ("f04_fastcancel_1s_", "f04_fastcancel_3s_")),
            ("stale", ("f64_", "f65_")), ("refill", ("f123_", "f124_", "f125_")),
            ("ofi_aligned", ("f66_algo_ofi8_align__", "f68_algo_ofi32_align__")),
            ("ofi_opposed", ("f67_algo_ofi8_oppose__", "f69_algo_ofi32_oppose__")),
            ("trend_aligned", ("f76_algo_trend8_align__", "f78_algo_trend32_align__")),
            ("trend_opposed", ("f77_algo_trend8_oppose__", "f79_algo_trend32_oppose__")),
        ]:
            ids = [idx for p in prefixes for idx, name in filtered if name.startswith(p)]
            if len(ids) != len(prefixes):
                raise ValueError(f"尺度组不完整 {label}")
            yield f"{label}_{side}", ids, basis(len(ids)), ["Level", "Slope", "Curvature"][:len(ids)]


class Recipe:
    def __init__(self, exchange):
        doc = manifest(exchange)
        self.exchange = exchange
        self.scope = doc["content_sha256"]
        rows = doc["features"]
        self.raw = [r["model_column"] for r in rows]
        self.groups = list(_clusters(rows))
        self.f = {k: [next(r["index"] for r in rows if r["direction"] == s
                           and r["original_column"].startswith(f"f{k}_")) for s in SIDES]
                  for k in (*range(54, 58), *range(91, 97))}
        self.products = np.array([self.f[k] for k in range(91, 97)])
        names = self.raw.copy()
        sources = [[i] for i in range(len(names))]
        used = set()
        for label, ids, b, suffixes in self.groups:
            if used.intersection(ids):
                raise ValueError("尺度组重叠")
            used.update(ids)
            for i, suffix in zip(ids, suffixes, strict=True):
                names[i] = label + "_" + suffix
                sources[i] = ids
        for j, side in enumerate(SIDES):
            i = self.f[55][j]
            names[i] = "weakest_family_" + side
            sources[i] = [self.f[k][j] for k in range(54, 58)]
        self.keep = [i for i in range(len(names)) if i not in self.products.ravel()]
        self.names = [names[i] for i in self.keep] + [f"z_{k}" for k in range(91, 97)]
        self.sources = [sources[i] for i in self.keep] + [list(self.f[54])+pair.tolist() for pair in self.products]
        self.fixed = [self.keep.index(i) for i in self.f[54]] + list(range(len(self.keep), len(self.names)))

    def encode(self, raw):
        x = np.asarray(raw, dtype=np.float64)
        if x.ndim != 2 or x.shape[1] != len(self.raw) or np.isinf(x).any():
            raise ValueError("原始矩阵维度或数值无效")
        z, audit = recover(x[:, self.f[54]], x[:, self.products])
        y = x.copy()
        for _, ids, b, _ in self.groups:
            # 某一项缺失时原样保留该行及缺失模式，避免让一项缺失污染整组。
            block = x[:, ids]
            mask = np.isfinite(block).all(axis=1)
            block[mask] = block[mask] @ b
            y[:, ids] = block
        for j in range(2):
            ids = [self.f[k][j] for k in range(54, 58)]
            valid = np.isfinite(x[:, ids]).all(axis=1)
            y[valid, ids[1]] = x[np.ix_(valid, ids)] @ np.array([-1., 4., -1., -1.])
        return np.column_stack((y[:, self.keep], z)), audit

    def decode(self, encoded, missing):
        """缺失掩码只用于原矩阵对账，不作为训练特征。"""
        x = np.empty((len(encoded), len(self.raw)), dtype=float)
        x[:, self.keep] = encoded[:, :len(self.keep)]
        x[:, self.products] = np.nan_to_num(encoded[:, -6:], nan=0.)[:, :, None] * x[:, None, self.f[54]]
        for j in range(2):
            ids = [self.f[k][j] for k in range(54, 58)]
            valid = np.isfinite(x[:, ids]).all(axis=1)
            x[valid, ids[1]] = x[np.ix_(valid, ids)].mean(axis=1)
        for _, ids, b, _ in self.groups:
            block = x[:, ids]
            mask = np.isfinite(block).all(axis=1)
            block[mask] = block[mask] @ b.T
            x[:, ids] = block
        x[missing] = np.nan
        return x

    def discarded(self, chosen):
        # 用逆变换确定丢失的原列，已保留的 F54 不应作为删除列重复交给残差树。
        omitted = set(range(len(self.names))) - set(chosen)
        lost = {self.keep[j] for j in omitted if j < len(self.keep)}
        for _, ids, _, _ in self.groups:
            if lost.intersection(ids):
                lost.update(ids)
        for side in range(2):
            if any(self.f[k][side] in lost for k in (54, 56, 57)):
                lost.add(self.f[55][side])
            for j, pair in enumerate(self.products):
                if self.f[54][side] in lost or len(self.keep)+j in omitted:
                    lost.add(int(pair[side]))
        return sorted(lost)

    def document(self, order=()):
        return dict(exchange=self.exchange, scope_sha256=self.scope, raw_columns=self.raw,
                    outputs=self.names, raw_sources=self.sources, product_indices=self.products.tolist(),
                    attention=self.f[54], weak="4*F55-F54-F56-F57", families=member_groups(self.exchange),
                    missing="scale block identity if incomplete; retain raw mask for audit; z unsupported stays null",
                    clusters=[dict(name=name, inputs=ids, matrix=b.tolist(), axes=labels)
                              for name, ids, b, labels in self.groups],
                    path={str(k):dict(kept=list(order[:k]), discarded=self.discarded(order[:k]))
                          for k in KS} if len(order) else {})
