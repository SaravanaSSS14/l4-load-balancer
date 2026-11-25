package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"hash/fnv"
	"io"
	"log"
	"math/rand"
	"net"
	"net/http"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"acnlb/internal/config"
	"acnlb/internal/zipf"
)

type Record struct {
	ts       int64
	region   string
	clientIP string
	proto    string
	reqID    string
	key      int
	latency  float64 // ms, from the scheduled send time
	outcome  string  // ok, timeout, reset or error
	seenIP   string
	backend  string
	cache    string
}

func main() {
	cfg, err := config.Load("config.yaml")
	if err != nil {
		log.Fatalf("failed to load config: %v", err)
	}

	os.MkdirAll("/results", 0755)
	f, err := os.Create("/results/gen.csv")
	if err != nil {
		f, _ = os.Create("gen.csv")
	}
	defer f.Close()
	fmt.Fprintln(f, "ts_unix_ms,region,client_ip,proto,req_id,key,latency_ms,outcome,seen_ip,backend,cache")

	records := make(chan Record, 10000)
	var allRecords []Record

	var readerWg sync.WaitGroup
	readerWg.Add(1)
	go func() {
		defer readerWg.Done()
		for r := range records {
			allRecords = append(allRecords, r)
			fmt.Fprintf(f, "%d,%s,%s,%s,%s,%d,%.3f,%s,%s,%s,%s\n",
				r.ts, r.region, r.clientIP, r.proto, r.reqID, r.key, r.latency, r.outcome, r.seenIP, r.backend, r.cache)
		}
	}()

	var wg sync.WaitGroup
	var inflightWg sync.WaitGroup

	ctx, cancel := context.WithTimeout(context.Background(), cfg.Traffic.Duration)
	defer cancel()

	for i, region := range cfg.Regions {
		wg.Add(1)
		go runRegion(ctx, cfg, i, region, records, &wg, &inflightWg)
	}

	wg.Wait()
	inflightWg.Wait()
	close(records)
	readerWg.Wait()

	printSummary(cfg, allRecords)
}

func runRegion(ctx context.Context, cfg *config.Config, idx int, region config.Region, records chan<- Record, wg *sync.WaitGroup, inflightWg *sync.WaitGroup) {
	defer wg.Done()

	// Seed from the region's position. Seeding from len(name) gave eu-west
	// and us-east the same stream (BUG-02).
	r := rand.New(rand.NewSource(cfg.Traffic.Seed + int64(idx+1)*7919))
	z := zipf.New(cfg.Traffic.Keys, cfg.Traffic.ZipfAlpha)

	rate := cfg.Traffic.RatePerRegion
	var reqNum uint64

	// Keep an absolute schedule: each send time is the previous one plus an
	// exponential gap, no matter how long the loop itself took. Latency is
	// measured from this scheduled time, so a slow system can't hide its
	// delays by slowing the generator down (BUG-05, BUG-06).
	next := time.Now()
	for {
		next = next.Add(time.Duration(r.ExpFloat64() / rate * float64(time.Second)))

		select {
		case <-ctx.Done():
			return
		case <-time.After(time.Until(next)):
		}

		reqNum++
		key := z.Sample(r)

		h := fnv.New32a()
		h.Write([]byte(fmt.Sprintf("%d", key)))
		aliasIdx := int(h.Sum32()) % region.Clients

		// 10.10.x.y where x is the region's subnet and y = aliasIdx+1
		base := region.Prefix().Addr().As4()
		clientIP := fmt.Sprintf("%d.%d.%d.%d", base[0], base[1], base[2], aliasIdx+1)

		// Optional heavy hitter: a share of every region's requests come
		// from one client address, like many users behind one NAT gateway.
		// The extra random draw only happens when the option is on, so runs
		// without it keep exactly the same traffic.
		if cfg.Traffic.HeavyShare > 0 && r.Float64() < cfg.Traffic.HeavyShare {
			clientIP = cfg.Traffic.HeavyClient
		}

		p := r.Float64()
		proto := "tcp"
		if p > cfg.Traffic.Mix["tcp"] {
			if p > cfg.Traffic.Mix["tcp"]+cfg.Traffic.Mix["udp"] {
				proto = "http"
			} else {
				proto = "udp"
			}
		}

		inflightWg.Add(1)
		go sendRequest(cfg, region, clientIP, proto, fmt.Sprintf("%s-%d", region.Name, reqNum), key, next, records, inflightWg)
	}
}

// classify turns a failed request into an outcome. A timeout means nobody
// answered in time; anything else after we got a connection (EOF, RST) means
// the connection was cut under us, which is what a backend going away looks
// like from the client.
func classify(err error) string {
	var ne net.Error
	if errors.As(err, &ne) && ne.Timeout() {
		return "timeout"
	}
	return "reset"
}

// parseResp reads "RESP <req> <key> <backend> <seen_ip> [hit|miss]".
func parseResp(resp string, rec *Record) bool {
	parts := strings.Fields(resp)
	if len(parts) < 5 || parts[0] != "RESP" {
		return false
	}
	rec.backend = parts[3]
	rec.seenIP = parts[4]
	if len(parts) >= 6 {
		rec.cache = parts[5]
	}
	return true
}

func sendRequest(cfg *config.Config, region config.Region, clientIP string, proto, reqID string, key int, start time.Time, records chan<- Record, inflightWg *sync.WaitGroup) {
	defer inflightWg.Done()
	rec := Record{
		ts:       start.UnixMilli(),
		region:   region.Name,
		clientIP: clientIP,
		proto:    proto,
		reqID:    reqID,
		key:      key,
		outcome:  "timeout",
	}
	defer func() {
		rec.latency = float64(time.Since(start).Microseconds()) / 1000
		records <- rec
	}()

	// No silent fallback to the container's own address any more (BUG-07):
	// if the alias isn't there the request fails and is logged as an error.
	dialer := &net.Dialer{
		Timeout:   cfg.Traffic.Timeout,
		LocalAddr: &net.TCPAddr{IP: net.ParseIP(clientIP)},
	}
	deadline := start.Add(cfg.Traffic.Timeout)
	msg := fmt.Sprintf("REQ %s %d %s %d\n", reqID, key, region.Name, start.UnixNano())

	switch proto {
	case "tcp":
		conn, err := dialer.Dial("tcp", net.JoinHostPort(cfg.Switch.ClientIP, strconv.Itoa(cfg.Server.TCPPort)))
		if err != nil {
			rec.outcome = "error"
			return
		}
		defer conn.Close()
		conn.SetDeadline(deadline)
		if _, err := conn.Write([]byte(msg)); err != nil {
			rec.outcome = classify(err)
			return
		}
		resp, err := bufio.NewReader(conn).ReadString('\n')
		if err != nil {
			rec.outcome = classify(err)
			return
		}
		if parseResp(resp, &rec) {
			rec.outcome = "ok"
		}
	case "udp":
		sAddr, _ := net.ResolveUDPAddr("udp", net.JoinHostPort(cfg.Switch.ClientIP, strconv.Itoa(cfg.Server.UDPPort)))
		conn, err := net.DialUDP("udp", &net.UDPAddr{IP: net.ParseIP(clientIP)}, sAddr)
		if err != nil {
			rec.outcome = "error"
			return
		}
		defer conn.Close()
		conn.SetDeadline(deadline)
		conn.Write([]byte(msg))
		buf := make([]byte, 1024)
		n, err := conn.Read(buf)
		if err != nil {
			return // a lost datagram just looks like a timeout
		}
		if parseResp(string(buf[:n]), &rec) {
			rec.outcome = "ok"
		}
	case "http":
		client := &http.Client{
			Transport: &http.Transport{DialContext: dialer.DialContext, DisableKeepAlives: true},
			Timeout:   time.Until(deadline),
		}
		url := fmt.Sprintf("http://%s/key/%d?req=%s&region=%s",
			net.JoinHostPort(cfg.Switch.ClientIP, strconv.Itoa(cfg.Server.HTTPPort)), key, reqID, region.Name)
		resp, err := client.Get(url)
		if err != nil {
			var op *net.OpError
			if errors.As(err, &op) && op.Op == "dial" {
				rec.outcome = "error"
			} else {
				rec.outcome = classify(err)
			}
			return
		}
		defer resp.Body.Close()
		body, err := io.ReadAll(resp.Body)
		if err != nil {
			rec.outcome = classify(err)
			return
		}
		if parseResp(string(body), &rec) {
			rec.outcome = "ok"
		}
	}
}

func percentile(sorted []float64, q float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	return sorted[int(q*float64(len(sorted)-1))]
}

func printSummary(cfg *config.Config, records []Record) {
	fmt.Println("\n=== Traffic Summary ===")

	// by region and proto
	type stat struct {
		sent, ok, failed int
		latencies        []float64
	}
	stats := make(map[string]map[string]*stat)
	keyCounts := make(map[int]int)
	outcomes := make(map[string]int)
	perBackend := make(map[string]int)
	hits := 0

	for _, r := range records {
		if stats[r.region] == nil {
			stats[r.region] = make(map[string]*stat)
		}
		if stats[r.region][r.proto] == nil {
			stats[r.region][r.proto] = &stat{}
		}

		s := stats[r.region][r.proto]
		s.sent++
		outcomes[r.outcome]++
		if r.outcome == "ok" {
			s.ok++
			s.latencies = append(s.latencies, r.latency)
			perBackend[r.backend]++
			if r.cache == "hit" {
				hits++
			}
		} else {
			s.failed++
		}
		keyCounts[r.key]++
	}

	for _, reg := range cfg.Regions {
		fmt.Printf("Region: %s\n", reg.Name)
		for _, proto := range []string{"tcp", "udp", "http"} {
			s := stats[reg.Name][proto]
			if s == nil || s.sent == 0 {
				continue
			}
			sort.Float64s(s.latencies)
			fmt.Printf("  %-4s: Sent %5d | OK %5d | Failed %4d | p50 %7.2f ms | p95 %7.2f ms | p99 %7.2f ms\n",
				proto, s.sent, s.ok, s.failed,
				percentile(s.latencies, 0.50), percentile(s.latencies, 0.95), percentile(s.latencies, 0.99))
		}
	}

	fmt.Printf("\nOutcomes: ok %d | timeout %d | reset %d | error %d\n",
		outcomes["ok"], outcomes["timeout"], outcomes["reset"], outcomes["error"])

	if len(perBackend) > 0 {
		var ids []string
		for id := range perBackend {
			ids = append(ids, id)
		}
		sort.Strings(ids)
		fmt.Println("Answered by:")
		for _, id := range ids {
			fmt.Printf("  %-10s %6d (%.1f%%)\n", id, perBackend[id], 100*float64(perBackend[id])/float64(outcomes["ok"]))
		}
		fmt.Printf("Cache hit rate: %.1f%%\n", 100*float64(hits)/float64(outcomes["ok"]))
	}

	type kc struct{ key, count int }
	var kcs []kc
	for k, c := range keyCounts {
		kcs = append(kcs, kc{k, c})
	}
	sort.Slice(kcs, func(i, j int) bool { return kcs[i].count > kcs[j].count })

	fmt.Printf("\nTop 5 Keys (Total reqs: %d):\n", len(records))
	for i := 0; i < 5 && i < len(kcs); i++ {
		share := float64(kcs[i].count) / float64(len(records)) * 100
		fmt.Printf("  Key %4d: %4d reqs (%.1f%%)\n", kcs[i].key, kcs[i].count, share)
	}
	fmt.Println("=======================")
}
