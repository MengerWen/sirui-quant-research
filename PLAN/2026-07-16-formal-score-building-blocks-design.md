# Formal Score Building Blocks Design

## Boundary and module choice

The implementation is split into three importable AlgoBench modules. `formal_primitives.py` contains scalar, side-effect-free implementations of PLAN §3.1–§3.8. It owns validation, hard `[09:30,10:30)` and trading-segment boundaries, and the reserved historical-activity-rate argument. It does not read files, query Doris, mutate an order book, or infer missing inputs. `formal_aggregation.py` converts direct, pair, and chain evidence into one capped score per order, constructs factor-specific right-censoring flags, and aggregates an existing formal lifecycle frame. `formal_naming.py` validates and joins the twelve mandatory name dimensions in their frozen order.

Scalar functions were chosen over a stateful scoring engine because every formula can be tested against the PLAN equation without constructing replay state. A vector-only NumPy API would be shorter for batch computation but would hide invalid lifecycle transitions through broadcasting and implicit NaNs. A class hierarchy per factor would add configuration machinery before any formal factor exists. The selected boundary keeps formulas reusable while leaving factor registration and batch orchestration for later work.

## Formula decisions

Wall distance is absolute elapsed seconds. Event distance is the number of messages strictly between two sequence numbers, `max(abs(seq2-seq1)-1, 0)`. Events on different dates, outside `[09:30,10:30)`, or in different caller-supplied trading-segment IDs have zero wall/event/hybrid kernels. The first batch implements wall, event, and geometric hybrid kernels. A `historical_activity_rate` argument is reserved but rejected with `NotImplementedError` when supplied.

All score kernels validate non-negative inputs and positive scales. Invalid physical lifecycle values are rejected or marked unavailable; no clipping is used to conceal them. `Q_ca_event` is calculated exactly as `remaining_before - remaining_after`. Marketability is one for a market order with a trustworthy opponent BBO, one for a crossing limit/effective U price, and exponentially decays by non-crossing tick distance. Missing action-before inputs return NaN. Execution speed is the submitted-quantity-normalized sum of trade quantity times its causal time kernel.

## Aggregation and observability

Evidence assignments carry one or more participant order IDs. Taking the maximum per participant implements direct evidence merge and automatically makes pair scores fall to both orders and chain scores to every node. The aggregator receives the formal lifecycle plus the resulting score vector and a factor-specific `observable_for_<logic>` column. Count and quantity baseline sets use their own eligibility fields; amount additionally requires `amount_reference_price_tick_pre`. Lifecycle quality, factor observability, and a non-missing score determine the factor-specific set.

Coverage denominators are the corresponding whole-window eligible totals. Factor shares use only determinable orders. When a preregistered coverage threshold is missed, only that share is NaN; its measured coverage, absolute activity, determinable denominator, and whole-window total remain auditable. Amount weights are `submit_qty * amount_reference_price_tick_pre / price_tick_scale`, with the repository default tick scale of 10,000, so absolute amount outputs use actual price units.

Each `HorizonSpec` registers a factor logic, anchor column, wall-kernel scale, power, and floor. The first-batch horizon is `theta * (-log(floor)) ** (1/p)`, with floor `0.01`; an anchor is observable only if it lies in the evidence window and `anchor + H <= 10:30`. No event after 10:30 is inspected.
