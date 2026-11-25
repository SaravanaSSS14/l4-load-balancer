package balancer

import (
	"fmt"
	"hash/fnv"
	"math"
	"sort"
	"strconv"
	"sync/atomic"
)

// New returns the policy with the given name. virtualNodes is used by the
// two ring policies, epsilon only by "bounded".
func New(name string, virtualNodes int, epsilon float64) (Policy, error) {
	if virtualNodes <= 0 {
		virtualNodes = 100
	}
	switch name {
	case "roundrobin", "rr":
		return &RoundRobin{}, nil
	case "hash":
		return &ModHash{}, nil
	case "leastloaded", "ll":
		return &LeastLoaded{}, nil
	case "consistent", "ch":
		return &Consistent{vnodes: virtualNodes}, nil
	case "bounded":
		if epsilon <= 0 {
			epsilon = 0.25
		}
		return &Bounded{Consistent: Consistent{vnodes: virtualNodes}, eps: epsilon}, nil
	}
	return nil, fmt.Errorf("unknown policy %q", name)
}

// hash64 is FNV-1a followed by a splitmix64 finalizer. FNV alone spreads
// short, similar strings like "10.10.1.3" and "10.10.1.4" poorly.
func hash64(s string) uint64 {
	h := fnv.New64a()
	h.Write([]byte(s))
	x := h.Sum64()
	x ^= x >> 30
	x *= 0xbf58476d1ce4e5b9
	x ^= x >> 27
	x *= 0x94d049bb133111eb
	x ^= x >> 31
	return x
}

// RoundRobin ignores the client and cycles through the healthy backends.
type RoundRobin struct {
	healthy []*Backend
	next    atomic.Uint64
}

func (p *RoundRobin) Name() string               { return "roundrobin" }
func (p *RoundRobin) Rebuild(healthy []*Backend) { p.healthy = healthy }
func (p *RoundRobin) Pick(string) *Backend {
	n := p.next.Add(1) - 1
	return p.healthy[n%uint64(len(p.healthy))]
}

// ModHash is the textbook hash(client) mod N. Every client sticks to one
// backend, but when N changes almost every client moves.
type ModHash struct {
	healthy []*Backend
}

func (p *ModHash) Name() string               { return "hash" }
func (p *ModHash) Rebuild(healthy []*Backend) { p.healthy = healthy }
func (p *ModHash) Pick(clientIP string) *Backend {
	return p.healthy[hash64(clientIP)%uint64(len(p.healthy))]
}

// LeastLoaded sends each connection to the backend with the fewest open
// connections. Ties are broken by rotating the starting point, otherwise the
// first backend in the list would soak up every tie.
type LeastLoaded struct {
	healthy []*Backend
	next    atomic.Uint64
}

func (p *LeastLoaded) Name() string               { return "leastloaded" }
func (p *LeastLoaded) Rebuild(healthy []*Backend) { p.healthy = healthy }
func (p *LeastLoaded) Pick(string) *Backend {
	n := len(p.healthy)
	start := int(p.next.Add(1) % uint64(n))
	best := p.healthy[start]
	for i := 1; i < n; i++ {
		b := p.healthy[(start+i)%n]
		if b.Active() < best.Active() {
			best = b
		}
	}
	return best
}

// Consistent is a hash ring with virtual nodes. When a backend leaves, only
// the clients that were on it move; everyone else keeps their backend.
type Consistent struct {
	vnodes int
	ring   []ringPoint
}

type ringPoint struct {
	hash uint64
	b    *Backend
}

func (p *Consistent) Name() string { return "consistent" }

func (p *Consistent) Rebuild(healthy []*Backend) {
	ring := make([]ringPoint, 0, len(healthy)*p.vnodes)
	for _, b := range healthy {
		for i := 0; i < p.vnodes; i++ {
			ring = append(ring, ringPoint{hash64(b.ID + "#" + strconv.Itoa(i)), b})
		}
	}
	sort.Slice(ring, func(i, j int) bool { return ring[i].hash < ring[j].hash })
	p.ring = ring
}

// home is the index of the first ring point at or after the client's hash.
func (p *Consistent) home(clientIP string) int {
	h := hash64(clientIP)
	i := sort.Search(len(p.ring), func(i int) bool { return p.ring[i].hash >= h })
	if i == len(p.ring) {
		i = 0
	}
	return i
}

func (p *Consistent) Pick(clientIP string) *Backend {
	return p.ring[p.home(clientIP)].b
}

// Bounded is consistent hashing with bounded loads (Mirrokni, Thorup and
// Zadimoghaddam, SODA 2018; the same idea is in HAProxy's hash-balance-factor).
// A client goes to its usual place on the ring unless that backend already
// has more than (1+eps) times the average number of open connections; then
// it walks on round the ring to the next backend with room. Clients keep
// their backend almost all the time, but a few hot clients can no longer
// bury one backend while the others sit idle.
type Bounded struct {
	Consistent
	eps     float64
	healthy []*Backend
}

func (p *Bounded) Name() string { return "bounded" }

func (p *Bounded) Rebuild(healthy []*Backend) {
	p.Consistent.Rebuild(healthy)
	p.healthy = healthy
}

func (p *Bounded) Pick(clientIP string) *Backend {
	var total int64
	for _, b := range p.healthy {
		total += b.Active()
	}
	// +1 counts the connection we are placing now, so the limit is never 0.
	limit := int64(math.Ceil((1 + p.eps) * float64(total+1) / float64(len(p.healthy))))

	i := p.home(clientIP)
	for n := 0; n < len(p.ring); n++ {
		if b := p.ring[(i+n)%len(p.ring)].b; b.Active() < limit {
			return b
		}
	}
	return p.ring[i].b
}
