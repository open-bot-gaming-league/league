// Command runner prints league.RunnerVersion(), for TestRunnerVersionStamp.
package main

import (
	"fmt"

	"github.com/open-bot-gaming-league/league/poker/engine/league"
)

func main() { fmt.Println(league.RunnerVersion()) }
