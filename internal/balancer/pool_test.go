package balancer

import (
	"sync"
	"testing"
)

// SetPolicy must take effect on the next Pick, only route to healthy
// backends, and be safe while other goroutines are picking.
func TestSetPolicyWhilePicking(t *testing.T) {
	pool := makePool(t, "consistent", 5)
	pool.SetUp(pool.Backends()[2], false)

	var wg sync.WaitGroup
	stop := make(chan struct{})
	for g := 0; g < 4; g++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				select {
				case <-stop:
					return
				default:
					if b := pool.Pick("10.10.5.1"); b == nil || !b.Up() {
						t.Error("picked a missing or down backend")
						return
					}
				}
			}
		}()
	}
	for _, name := range []string{"roundrobin", "maglev", "sticky", "bounded", "p2c"} {
		p, err := New(name, 100, 0.25, 0)
		if err != nil {
			t.Fatal(err)
		}
		pool.SetPolicy(p)
		if got := pool.Policy().Name(); got != name {
			t.Fatalf("policy is %s, want %s", got, name)
		}
	}
	close(stop)
	wg.Wait()

	// round robin over the 4 healthy backends: one client visits all of them
	p, _ := New("roundrobin", 100, 0.25, 0)
	pool.SetPolicy(p)
	seen := map[string]bool{}
	for i := 0; i < 8; i++ {
		seen[pool.Pick("10.10.5.1").ID] = true
	}
	if len(seen) != 4 {
		t.Fatalf("round robin after switch visited %d backends, want 4", len(seen))
	}
}
