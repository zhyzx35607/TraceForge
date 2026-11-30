package incident

import "testing"

func TestRetry(t *testing.T) {
 if got := TotalByRequest([]string{"a", "b", "a"}, []int{2, 3, 2}); got != 5 { t.Fatalf("total = %d; want 5", got) }
}

func TestEmpty(t *testing.T) {
 if got := TotalByRequest(nil, nil); got != 0 { t.Fatalf("total = %d; want 0", got) }
}
