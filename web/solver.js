/* All weights are multiples of the displayed increment. Only requested limits enter feasibility. */
const ranking = {
  precision: ["error", "cost", "batches"],
  cost: ["cost", "batches", "error"],
  lean: ["batches", "cost", "error"],
};
const EPS = 1e-9;
function penalty(value, [low, target, high], fallback) {
  if (target === null) return 0;
  const bound = value < target ? low : high;
  return (
    Math.abs(value - target) /
    (bound === null || bound === target ? fallback : Math.abs(bound - target))
  );
}
function trial(order, lots, step) {
  const plans = [],
    weights = Array(lots.length).fill(0);
  const available = lots.map((lot) =>
    order.family === "不限" || order.family === lot.family
      ? Math.floor(lot.stock[order.stock] / step) * step
      : 0,
  );
  const capacity = available.filter((kg) => kg >= order.minKg).reduce((a, b) => a + b, 0);
  function take(i, remaining) {
    if (i < lots.length) {
      const cap = Math.min(available[i], remaining);
      const start = i === lots.length-1 ? Math.max(0,Math.ceil((remaining-(order.overflow||0))/step)*step) : 0;
      for (let kg = start; kg <= cap; kg += step) {
        if (kg && kg < order.minKg) continue;
        weights[i] = kg;
        take(i + 1, remaining - kg);
      }
      weights[i] = 0;
      return;
    }
    const total=weights.reduce((a,b)=>a+b,0);
    if(total<order.kg || total>order.kg+(order.overflow||0)) return;
    const sum = (key) => weights.reduce((v, kg, j) => v + kg * lots[j][key], 0);
    const plan = {
      total, weights: [...weights],
      batches: weights.filter(Boolean).length,
      cost: sum("price"),
      error: 0,
    };
    for (const key of ["bloom", "visc"]) {
      const bounds = order[key];
      if (!bounds) continue;
      const value = sum(key) / total;
      const [low, , high] = bounds;
      if ((low !== null && value < low - EPS) || (high !== null && value > high + EPS)) return;
      plan[key] = value;
      plan.error += penalty(value, bounds, key === "bloom" ? 2 : 0.05);
    }
    plans.push(plan);
  }
  if (capacity >= order.kg) take(0, order.kg+(order.overflow||0));
  plans.sort((a, b) => {
    for (const key of ranking[order.style]) {
      const diff = a[key] - b[key];
      if (Math.abs(diff) > EPS) return diff;
    }
    for (let i = 0; i < weights.length; i++)
      if (a.weights[i] !== b.weights[i]) return a.weights[i] - b.weights[i];
    return 0;
  });
  return { plans, available, capacity };
}
