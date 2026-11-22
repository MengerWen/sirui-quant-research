"""Runtime binding for the indicative-auction C++ algorithm."""
from array import array
import ctypes as ct
from functools import lru_cache
import hashlib
import operator
import os
from pathlib import Path


@lru_cache(maxsize=1)
def auction_build():
    mode = os.environ.get("SIRUI_AUCTION_ENGINE", "auto")
    if mode not in ("auto", "native", "python"):
        raise ValueError("auction engine must be auto, native or python")
    if mode == "python":
        return None
    workspace = Path(__file__).resolve().parents[2]
    name = "indicative_auction.dll" if os.name == "nt" else "libindicative_auction.so"
    explicit = os.environ.get("SIRUI_AUCTION_LIBRARY")
    path = Path(explicit) if explicit else workspace.parent / ".local-output/native/bin" / name
    if mode == "auto" and not explicit and not path.exists():
        return None
    library = ct.CDLL(str(path.resolve(strict=True)))
    library.indicative_auction_source.restype = ct.c_char_p
    expected = hashlib.sha256((workspace / "native/indicative_auction.cpp").read_bytes()).hexdigest()
    if library.indicative_auction_source() != expected.encode("ascii"):
        raise ValueError("auction binary differs from its source")
    library.indicative_auction_v1.argtypes = [ct.c_int, ct.c_int64, ct.c_int64, ct.c_int64, ct.c_int64,
                                              ct.c_void_p, ct.c_size_t, ct.c_void_p, ct.c_size_t, ct.c_void_p]
    library.indicative_auction_v1.restype = ct.c_int
    return library


def clear_book(book, policy, reference, tick, market_buy=0, market_sell=0):
    lib = auction_build()
    if lib is None:
        return None
    try:
        scalar = array("q", map(operator.index, (reference, tick, market_buy, market_sell)))
        bids = array("q", (operator.index(x) for pair in book.bid_book.items() for x in pair))
        asks = array("q", (operator.index(x) for pair in book.ask_book.items() for x in pair))
    except (TypeError, OverflowError):
        return None
    output = (ct.c_int64 * 3)()
    status = lib.indicative_auction_v1(policy, *scalar, bids.buffer_info()[0], len(bids)//2,
                                       asks.buffer_info()[0], len(asks)//2, output)
    if status == 2:
        raise ValueError("ambiguous Shenzhen auction requires a positive reference price")
    if status == 3:
        raise ValueError("auction reference does not uniquely determine price")
    if status == 5:
        raise MemoryError("auction level allocation failed")
    if status in (1, 4):
        return None
    if status:
        raise RuntimeError(f"unexpected auction status {status}")
    return tuple(output)
