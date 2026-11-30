use incident::calculate;
#[test]
fn values() { assert_eq!(calculate(&[2, 3]), 5); }
#[test]
fn empty() { assert_eq!(calculate(&[]), 0); }
