package incident

func TotalByRequest(ids []string, amounts []int) int {
 total := 0
 for i := range ids {
  total += amounts[i]
 }
 return total
}
