// Command runner prints session.RunnerVersion(), for TestRunnerVersionStamp.
package main

import (
	"fmt"

	"github.com/open-bot-gaming-league/league/poker/arena/session"
)

func main() { fmt.Println(session.RunnerVersion()) }
