package config

import (
	"fmt"
	"net/netip"
	"os"
	"time"

	"gopkg.in/yaml.v3"
)

type Config struct {
	Server  ServerConfig  `yaml:"server"`
	Switch  SwitchConfig  `yaml:"switch"`
	Regions []Region      `yaml:"regions"`
	Traffic TrafficConfig `yaml:"traffic"`
	LB      LBConfig      `yaml:"lb"`
	Backend BackendConfig `yaml:"backend"`
}

type LBConfig struct {
	Policy         string        `yaml:"policy"` // roundrobin, hash, leastloaded, p2c, consistent, bounded, sticky
	Backends       []BackendSpec `yaml:"backends"`
	HealthInterval time.Duration `yaml:"health_interval"`
	DialTimeout    time.Duration `yaml:"dial_timeout"`
	VirtualNodes   int           `yaml:"virtual_nodes"`
	BoundEpsilon   float64       `yaml:"bound_epsilon"`  // bounded and sticky
	StickyMaxAge   time.Duration `yaml:"sticky_max_age"` // sticky: re-check a client's backend after this long
}

type BackendSpec struct {
	ID   string `yaml:"id"`
	Addr string `yaml:"addr"`
}

// BackendConfig is the service model every backend runs: a fixed number of
// workers, and a small LRU cache. By default the cache holds per-client
// state (think TLS sessions or a user's data), since the client is all an L4
// balancer can route on; CacheKey "key" caches request keys instead. A cache
// hit is served in about HitTime, anything else in about MissTime.
type BackendConfig struct {
	Workers   int           `yaml:"workers"`
	CacheSize int           `yaml:"cache_size"`
	CacheKey  string        `yaml:"cache_key"` // client (default) or key
	HitTime   time.Duration `yaml:"hit_time"`
	MissTime  time.Duration `yaml:"miss_time"`
}

type ServerConfig struct {
	ID       string `yaml:"id"`
	TCPPort  int    `yaml:"tcp_port"`
	UDPPort  int    `yaml:"udp_port"`
	HTTPPort int    `yaml:"http_port"`
}

type SwitchConfig struct {
	ClientIP       string        `yaml:"client_ip"`
	ServerIP       string        `yaml:"server_ip"`
	TCPLossPenalty time.Duration `yaml:"tcp_loss_penalty"`
}

type Region struct {
	Name    string        `yaml:"name"`
	CIDR    string        `yaml:"cidr"`
	Clients int           `yaml:"clients"`
	Delay   time.Duration `yaml:"delay"`
	Jitter  time.Duration `yaml:"jitter"`
	Loss    float64       `yaml:"loss"`

	prefix netip.Prefix `yaml:"-"`
}

func (r *Region) Prefix() netip.Prefix {
	return r.prefix
}

type TrafficConfig struct {
	Duration      time.Duration      `yaml:"duration"`
	RatePerRegion float64            `yaml:"rate_per_region"`
	Keys          int                `yaml:"keys"`
	ZipfAlpha     float64            `yaml:"zipf_alpha"`
	Mix           map[string]float64 `yaml:"mix"`
	Timeout       time.Duration      `yaml:"timeout"`
	Seed          int64              `yaml:"seed"`
	HeavyShare    float64            `yaml:"heavy_share"`  // share of requests from one heavy client (0 = off)
	HeavyClient   string             `yaml:"heavy_client"` // its address; default 10.10.1.20
	Output        string             `yaml:"output"`
}

func Load(path string) (*Config, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var c Config
	if err := yaml.Unmarshal(data, &c); err != nil {
		return nil, err
	}

	if c.Traffic.HeavyShare > 0 && c.Traffic.HeavyClient == "" {
		c.Traffic.HeavyClient = "10.10.1.20"
	}

	for i := range c.Regions {
		prefix, err := netip.ParsePrefix(c.Regions[i].CIDR)
		if err != nil {
			return nil, fmt.Errorf("invalid CIDR %q for region %q: %v", c.Regions[i].CIDR, c.Regions[i].Name, err)
		}
		c.Regions[i].prefix = prefix
	}

	return &c, nil
}

func (c *Config) Lookup(ip netip.Addr) *Region {
	for i := range c.Regions {
		if c.Regions[i].prefix.Contains(ip) {
			return &c.Regions[i]
		}
	}
	return nil
}
