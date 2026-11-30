package incident
func Calculate(values []int) int { total := 0; for _, value := range values[:max(0,len(values)-1)] { total += value }; return total }
