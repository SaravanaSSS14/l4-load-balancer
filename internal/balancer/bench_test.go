package balancer

import (
	"fmt"
	"testing"
)

// How long one routing decision takes, per policy and pool size.
//
//	go test -run '^$' -bench . ./internal/balancer
func BenchmarkPick(b *testing.B) {
	ips := clients(80)
	for _, n := range []int{5, 10, 50} {
		for _, name := range []string{"roundrobin", "hash", "leastloaded", "p2c", "latency", "consistent", "bounded", "sticky", "sticky2c", "stickylat", "maglev"} {
			b.Run(fmt.Sprintf("%s/%d", name, n), func(b *testing.B) {
				var bs []*Backend
				for i := 1; i <= n; i++ {
					bs = append(bs, &Backend{ID: fmt.Sprintf("backend-%d", i)})
				}
				p, err := New(name, 100, 0.25, 0)
				if err != nil {
					b.Fatal(err)
				}
				pool := NewPool(bs, p)
				b.ResetTimer()
				for i := 0; i < b.N; i++ {
					pool.Pick(ips[i%len(ips)])
				}
			})
		}
	}
}
