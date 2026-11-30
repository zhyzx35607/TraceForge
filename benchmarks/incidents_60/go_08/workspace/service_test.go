package incident
import "testing"
func TestValues(t *testing.T) { if Calculate([]int{2,3}) != 5 { t.Fatal("values") } }
func TestEmpty(t *testing.T) { if Calculate(nil) != 0 { t.Fatal("empty") } }
