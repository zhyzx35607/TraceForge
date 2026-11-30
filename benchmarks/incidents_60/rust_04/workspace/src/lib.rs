pub fn calculate(values: &[i32]) -> i32 { values.iter().take(values.len().saturating_sub(1)).sum() }
