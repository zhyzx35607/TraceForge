export function calculate(values: number[]): number { return values.slice(0, -1).reduce((total, value) => total + value, 0); }
