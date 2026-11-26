// lb is the layer-4 load balancer. It sits where the echo server used to sit:
// the switch connects to it with a PROXY line in front of every TCP
// connection and UDP datagram, and lb forwards each one, PROXY line and all,
// to a backend chosen by the configured policy. Backends are health-checked
// so that one that disappears is taken out of the pool, and put back when it
// returns.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"acnlb/internal/balancer"
	"acnlb/internal/config"
	"acnlb/internal/proxyline"
)

var (
	cfg         *config.Config
	pool        *balancer.Pool
	dialTimeout = 200 * time.Millisecond

	// removed holds the backends taken out of the pool by hand through the
	// control API (live demo only): health checks keep them down until they
	// are added back. LB_REMOVED lists the ones that start out removed.
	removed = map[string]*atomic.Bool{}
)

func main() {
	var err error
	cfg, err = config.Load("config.yaml")
	if err != nil {
		log.Fatalf("failed to load config: %v", err)
	}

	name := cfg.LB.Policy
	if p := os.Getenv("LB_POLICY"); p != "" {
		name = p
	}
	policy, err := balancer.New(name, cfg.LB.VirtualNodes, cfg.LB.BoundEpsilon, cfg.LB.StickyMaxAge)
	if err != nil {
		log.Fatal(err)
	}
	if cfg.LB.DialTimeout > 0 {
		dialTimeout = cfg.LB.DialTimeout
	}

	var backends []*balancer.Backend
	for _, b := range cfg.LB.Backends {
		backends = append(backends, &balancer.Backend{ID: b.ID, Addr: b.Addr})
	}
	if len(backends) == 0 {
		log.Fatal("no backends in config")
	}
	pool = balancer.NewPool(backends, policy)
	for _, b := range backends {
		removed[b.ID] = new(atomic.Bool)
	}
	for _, id := range strings.Split(os.Getenv("LB_REMOVED"), ",") {
		for _, b := range backends {
			if b.ID == strings.TrimSpace(id) {
				removed[b.ID].Store(true)
				pool.SetUp(b, false)
			}
		}
	}

	events := openEvents("/results/lb_events.csv")
	pool.OnChange = func(b *balancer.Backend, up bool, healthy int) {
		state := "down"
		if up {
			state = "up"
		}
		log.Printf("%s is %s (%d healthy)", b.ID, state, healthy)
		events.write(b.ID, state, healthy)
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	interval := cfg.LB.HealthInterval
	if interval <= 0 {
		interval = 200 * time.Millisecond
	}
	for _, b := range backends {
		go healthCheck(b, interval)
	}

	go pool.Sample(10*time.Millisecond, 0.1)
	go serveTCP(cfg.Server.TCPPort)
	go serveTCP(cfg.Server.HTTPPort)
	go serveUDP(cfg.Server.UDPPort)
	go printStats(5 * time.Second)
	if addr := os.Getenv("LB_CONTROL"); addr != "" {
		go serveControl(addr)
	}

	log.Printf("lb running: policy=%s backends=%d", policy.Name(), len(backends))
	<-ctx.Done()
	log.Printf("shutting down, final counts: %s", statsLine())
}

// healthCheck opens (and immediately closes) a TCP connection to the backend
// every interval. A failed dial marks it down, a good one marks it up again.
func healthCheck(b *balancer.Backend, interval time.Duration) {
	addr := net.JoinHostPort(b.Addr, strconv.Itoa(cfg.Server.TCPPort))
	out := removed[b.ID]
	for range time.Tick(interval) {
		if out.Load() {
			pool.SetUp(b, false)
			continue
		}
		c, err := net.DialTimeout("tcp", addr, interval/2)
		if err != nil {
			pool.SetUp(b, false)
			continue
		}
		c.Close()
		if !out.Load() {
			pool.SetUp(b, true)
		}
	}
}

func serveTCP(port int) {
	ln, err := net.Listen("tcp", ":"+strconv.Itoa(port))
	if err != nil {
		log.Fatalf("tcp listen error on %d: %v", port, err)
	}
	for {
		conn, err := ln.Accept()
		if err != nil {
			continue
		}
		go handleTCP(conn, port)
	}
}

// pickAndDial picks a backend for the client and connects to it. If the
// connect fails the backend is marked down straight away (the health check
// will bring it back) and we try once more with whatever the policy picks
// next.
func pickAndDial(network, clientIP string, port int) (*balancer.Backend, net.Conn, error) {
	var lastErr error
	for try := 0; try < 2; try++ {
		b := pool.Pick(clientIP)
		if b == nil {
			return nil, nil, fmt.Errorf("no healthy backends")
		}
		conn, err := net.DialTimeout(network, net.JoinHostPort(b.Addr, strconv.Itoa(port)), dialTimeout)
		if err == nil {
			return b, conn, nil
		}
		pool.SetUp(b, false)
		lastErr = err
	}
	return nil, nil, lastErr
}

func handleTCP(client net.Conn, port int) {
	defer client.Close()

	line, src, br, err := proxyline.ReadHeader(client)
	if err != nil {
		return
	}

	b, server, err := pickAndDial("tcp", src.Addr().String(), port)
	if err != nil {
		return
	}
	defer server.Close()
	b.Acquire()
	defer b.Release()
	start := time.Now()
	defer func() { b.Observe(time.Since(start)) }()

	// Pass the PROXY line on so the backend still sees the real client.
	if _, err := io.WriteString(server, line); err != nil {
		return
	}

	// Copy both ways. Our traffic is one request and one response per
	// connection, so as soon as either side is done we close both. If the
	// backend dies mid-request the client sees the connection drop, which
	// is exactly the reset we want to count.
	done := make(chan struct{}, 2)
	go func() {
		io.Copy(server, br)
		done <- struct{}{}
	}()
	go func() {
		io.Copy(client, server)
		done <- struct{}{}
	}()
	<-done
}

func serveUDP(port int) {
	pc, err := net.ListenPacket("udp", ":"+strconv.Itoa(port))
	if err != nil {
		log.Fatalf("udp listen error on %d: %v", port, err)
	}
	buf := make([]byte, 65536)
	for {
		n, from, err := pc.ReadFrom(buf)
		if err != nil {
			continue
		}
		data := make([]byte, n)
		copy(data, buf[:n])
		go handleUDP(pc, from, data, port)
	}
}

// handleUDP forwards one datagram and relays the single reply. Each request
// from the generator arrives on its own socket, so there is no longer-lived
// UDP session to keep track of.
func handleUDP(pc net.PacketConn, from net.Addr, data []byte, port int) {
	_, src, _, _, err := proxyline.ReadUDPProxy(data)
	if err != nil {
		return
	}
	b, conn, err := pickAndDial("udp", src.Addr().String(), port)
	if err != nil {
		return
	}
	defer conn.Close()
	b.Acquire()
	defer b.Release()

	if _, err := conn.Write(data); err != nil {
		return
	}
	conn.SetReadDeadline(time.Now().Add(cfg.Traffic.Timeout))
	reply := make([]byte, 2048)
	n, err := conn.Read(reply)
	if err != nil {
		return
	}
	pc.WriteTo(reply[:n], from)
}

func statsLine() string {
	var parts []string
	for _, b := range pool.Backends() {
		state := ""
		if !b.Up() {
			state = " DOWN"
		}
		parts = append(parts, fmt.Sprintf("%s active=%d served=%d%s", b.ID, b.Active(), b.Served(), state))
	}
	return strings.Join(parts, " | ")
}

func printStats(every time.Duration) {
	for range time.Tick(every) {
		log.Printf("[%s, %d healthy] %s", pool.Policy().Name(), pool.Healthy(), statsLine())
	}
}

// serveControl is the classroom demo's handle on the LB (cmd/live): GET
// /status reports the policy and every backend, POST /policy?name=X swaps
// the policy. Only started when LB_CONTROL is set (scripts/live.sh), and
// only reachable from server-net.
func serveControl(addr string) {
	type backendStatus struct {
		ID      string `json:"id"`
		Up      bool   `json:"up"`
		Removed bool   `json:"removed"`
		Active  int64  `json:"active"`
		Served  int64  `json:"served"`
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/status", func(w http.ResponseWriter, r *http.Request) {
		out := struct {
			Policy   string          `json:"policy"`
			Backends []backendStatus `json:"backends"`
		}{Policy: pool.Policy().Name()}
		for _, b := range pool.Backends() {
			out.Backends = append(out.Backends, backendStatus{b.ID, b.Up(), removed[b.ID].Load(), b.Active(), b.Served()})
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(out)
	})
	mux.HandleFunc("/policy", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "POST only", http.StatusMethodNotAllowed)
			return
		}
		p, err := balancer.New(r.URL.Query().Get("name"), cfg.LB.VirtualNodes, cfg.LB.BoundEpsilon, cfg.LB.StickyMaxAge)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		pool.SetPolicy(p)
		log.Printf("policy switched to %s", p.Name())
		fmt.Fprintln(w, p.Name())
	})
	// POST /backend?id=backend-3&removed=1 takes a backend out of the pool;
	// removed=0 puts it back (it rejoins at its next good health check).
	mux.HandleFunc("/backend", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "POST only", http.StatusMethodNotAllowed)
			return
		}
		id, out := r.URL.Query().Get("id"), r.URL.Query().Get("removed") == "1"
		for _, b := range pool.Backends() {
			if b.ID != id {
				continue
			}
			removed[id].Store(out)
			if out {
				pool.SetUp(b, false)
				log.Printf("%s removed from the pool by hand", id)
			} else {
				log.Printf("%s added back to the pool by hand", id)
			}
			fmt.Fprintln(w, id)
			return
		}
		http.Error(w, "unknown backend", http.StatusNotFound)
	})
	log.Printf("control API on %s", addr)
	log.Fatal(http.ListenAndServe(addr, mux))
}

// eventLog records every pool change; the analysis lines these up against
// the client's requests to measure what each churn event cost.
type eventLog struct {
	mu sync.Mutex
	f  *os.File
}

func openEvents(path string) *eventLog {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0666)
	if err != nil {
		log.Printf("can't open %s (%v), pool changes will only be logged", path, err)
		return &eventLog{}
	}
	if st, _ := f.Stat(); st != nil && st.Size() == 0 {
		fmt.Fprintln(f, "ts_unix_ms,backend,state,healthy")
	}
	return &eventLog{f: f}
}

func (e *eventLog) write(id, state string, healthy int) {
	if e.f == nil {
		return
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	fmt.Fprintf(e.f, "%d,%s,%s,%d\n", time.Now().UnixMilli(), id, state, healthy)
}
