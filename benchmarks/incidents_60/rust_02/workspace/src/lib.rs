pub fn calculate(values: &[i32]) -> i32 { values.iter().take(values.len().saturating_sub(1)).sum() }
#[cfg(test)] mod tests { use super::*; #[test] fn values(){assert_eq!(calculate(&[2,3]),5)} #[test] fn empty(){assert_eq!(calculate(&[]),0)} }
