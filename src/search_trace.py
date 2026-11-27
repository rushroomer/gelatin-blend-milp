"""Observe native solver milestones without retaining solver vectors or handles."""

from contextvars import ContextVar
from math import floor, isfinite
from time import monotonic

live_observer = ContextVar("blend_live_observer", default=None)


def lot_mix(weight_rows, pool):
    """Compact composition by active run and physical lot."""
    mix = []
    for row in weight_rows:
        lots = {}
        for kg, item in zip(row, pool):
            if kg > 0:
                lots[item.batch_id] = lots.get(item.batch_id, 0) + int(kg)
        if lots:
            mix.append(lots)
    return mix


class SearchTrace:
    """One independent optimisation, in display units and with its own clock."""

    def __init__(
        self,
        direction="min",
        unit="分",
        best=None,
        bound=None,
        mix=None,
        label="",
        on_improvement=None,
    ):
        self.on_improvement = on_improvement
        self.observer = live_observer.get()
        self.label = label
        self.direction = direction
        self.unit = unit
        self.start = monotonic()
        self.last_poll = 0
        self.best, self.bound, self.nodes = best, bound, None
        self.mix = mix or []
        self.model = {}
        self.events = []
        self.record("start")

    def record(self, kind):
        # Retain both ends of long traces. Every retained point is an observed event.
        if len(self.events) >= 96:
            first_mix = next((i for i, e in enumerate(self.events) if e["mix"]), None)
            self.events = [
                e
                for i, e in enumerate(self.events)
                if i < 2 or i == first_mix or i % 2 == 0
            ]
        self.events.append(
            {
                "kind": kind,
                "ms": round(1000 * (monotonic() - self.start), 2),
                "best": self.best,
                "bound": self.bound,
                "nodes": self.nodes,
                "mix": self.mix,
            }
        )

        if kind == "candidate" and self.on_improvement is not None:
            self.on_improvement(self.best, self.mix)
        if self.observer:
            self.observer(
                (
                    self.label,
                    self.direction,
                    self.unit,
                    kind,
                    self.best,
                    self.bound,
                    self.nodes,
                )
            )

    def bind(self, solver, builder, composition):
        self.model = {
            "variables": builder.n_vars,
            "integer_variables": sum(builder.col_is_int),
            "constraints": len(builder.rows),
        }
        self.record("model")

        def observe(event, improved):
            now = monotonic()
            if not improved and now - self.last_poll < 0.35:
                return
            self.last_poll = now
            data = event.data_out
            prev = self.best, self.bound
            if data.mip_node_count >= 0:
                self.nodes = int(data.mip_node_count)
            raw = data.mip_dual_bound
            if isfinite(raw) and abs(raw) < 1e20:
                b = floor(-raw + 1e-6) if self.direction == "max" else float(raw)
                if self.bound is None or (
                    b < self.bound if self.direction == "max" else b > self.bound
                ):
                    self.bound = b
            if (
                improved
                and len(data.mip_solution) == builder.n_vars
                and isfinite(data.objective_function_value)
            ):
                value = (
                    round(-data.objective_function_value)
                    if self.direction == "max"
                    else float(data.objective_function_value)
                )
                if self.best is None or (
                    value >= self.best
                    if self.direction == "max"
                    else value <= self.best
                ):
                    self.best = value
                    self.mix = composition(data.mip_solution)
            if prev != (self.best, self.bound):
                self.record("candidate" if prev[0] != self.best else "bound")

        solver.cbMipImprovingSolution.subscribe(lambda e: observe(e, True))
        solver.cbMipInterrupt.subscribe(lambda e: observe(e, False))

    def finish(self, status, best=None, bound=None, mix=None):
        # The authoritative terminal values come from the independently checked result.
        self.best, self.bound, self.mix = best, bound, mix or []
        self.record("finish")
        return {
            "direction": self.direction,
            "unit": self.unit,
            "status": status,
            "model": self.model,
            "events": self.events,
        }
