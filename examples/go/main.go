// Example app: typed settings from env-plane.
//
//	esr login          # once per day; starts the agent
//	go run .
//
// or, without an agent (tests, CI):
//
//	ESR_OFFLINE=1 DATABASE_URL=sqlite:// SERVICE_TOKEN=x go run .
package main

import (
	"fmt"
	"os"
	"strings"

	esr "github.com/labsbit/esr-sdk/go"
)

type Settings struct {
	DatabaseURL string
	Debug       bool     `esr:"default=false"`
	Hosts       []string `esr:",default="`
	Token       string   `esr:"SERVICE_TOKEN"`
}

func main() {
	var s Settings
	if err := esr.Load(&s, esr.Project("shop"), esr.Version("main")); err != nil {
		fmt.Fprintln(os.Stderr, err) // says what is wrong and what to do; never a value
		os.Exit(1)
	}
	// Never print secrets; this only shows that they arrived.
	set := func(v string) string {
		if v == "" {
			return "empty"
		}
		return "set"
	}
	fmt.Printf("shop/main loaded: debug=%t hosts=%s database_url=%s token=%s\n",
		s.Debug, strings.Join(s.Hosts, ","), set(s.DatabaseURL), set(s.Token))
}
