package config

import (
	"net/netip"
	"os"
	"testing"
	"time"
)

func TestConfigLookup(t *testing.T) {
	c := &Config{
		Regions: []Region{
			{Name: "ap-south", CIDR: "10.10.1.0/24", prefix: netip.MustParsePrefix("10.10.1.0/24"), Delay: 2 * time.Millisecond},
		},
	}

	if r := c.Lookup(netip.MustParseAddr("10.10.1.5")); r == nil || r.Name != "ap-south" {
		t.Fatalf("expected to find ap-south, got %v", r)
	}

	if r := c.Lookup(netip.MustParseAddr("10.10.2.5")); r != nil {
		t.Fatalf("expected nil for unknown ip, got %v", r)
	}
}

func TestHeavyClientDefault(t *testing.T) {
	f := t.TempDir() + "/c.yaml"
	os.WriteFile(f, []byte("traffic:\n  heavy_share: 0.3\n"), 0o644)
	c, err := Load(f)
	if err != nil {
		t.Fatal(err)
	}
	if c.Traffic.HeavyClient != "10.10.1.20" {
		t.Fatalf("heavy client defaulted to %q", c.Traffic.HeavyClient)
	}
}
