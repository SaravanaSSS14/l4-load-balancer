// Package balancer holds the backend pool and the four routing policies the
// load balancer can run with.
package balancer

import (
	"sort"
	"sync"
	"sync/atomic"
)

type Backend struct {
	ID   string
	Addr string // IP only; the port depends on the protocol

	active atomic.Int64 // connections currently open through the LB
	served atomic.Int64 // connections sent here so far
	up     atomic.Bool
}

func (b *Backend) Active() int64 { return b.active.Load() }
func (b *Backend) Served() int64 { return b.served.Load() }
func (b *Backend) Up() bool      { return b.up.Load() }

// Acquire and Release bracket one proxied connection.
func (b *Backend) Acquire() {
	b.active.Add(1)
	b.served.Add(1)
}
func (b *Backend) Release() { b.active.Add(-1) }

// Policy picks a backend for a client. Rebuild is called with the new set of
// healthy backends (sorted by ID) every time the pool changes; Pick is only
// ever called with a non-empty set.
type Policy interface {
	Name() string
	Rebuild(healthy []*Backend)
	Pick(clientIP string) *Backend
}

// Pool tracks which backends are up and hands the healthy set to the policy.
type Pool struct {
	all    []*Backend
	policy Policy

	mu      sync.RWMutex
	healthy []*Backend

	// OnChange, if set, is called after a backend goes up or down.
	OnChange func(b *Backend, up bool, healthy int)
}

func NewPool(backends []*Backend, policy Policy) *Pool {
	p := &Pool{all: backends, policy: policy}
	for _, b := range backends {
		b.up.Store(true)
	}
	p.rebuild()
	return p
}

func (p *Pool) Backends() []*Backend { return p.all }
func (p *Pool) Policy() Policy       { return p.policy }

func (p *Pool) rebuild() {
	var healthy []*Backend
	for _, b := range p.all {
		if b.Up() {
			healthy = append(healthy, b)
		}
	}
	sort.Slice(healthy, func(i, j int) bool { return healthy[i].ID < healthy[j].ID })
	p.healthy = healthy
	p.policy.Rebuild(healthy)
}

// SetUp marks a backend up or down. It returns false if nothing changed.
func (p *Pool) SetUp(b *Backend, up bool) bool {
	p.mu.Lock()
	if b.Up() == up {
		p.mu.Unlock()
		return false
	}
	b.up.Store(up)
	p.rebuild()
	n := len(p.healthy)
	p.mu.Unlock()

	if p.OnChange != nil {
		p.OnChange(b, up, n)
	}
	return true
}

// Pick returns the backend for this client, or nil if none are up.
func (p *Pool) Pick(clientIP string) *Backend {
	p.mu.RLock()
	defer p.mu.RUnlock()
	if len(p.healthy) == 0 {
		return nil
	}
	return p.policy.Pick(clientIP)
}

func (p *Pool) Healthy() int {
	p.mu.RLock()
	defer p.mu.RUnlock()
	return len(p.healthy)
}
