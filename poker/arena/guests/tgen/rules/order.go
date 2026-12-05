package rules

// classOrder is the 169 starting-hand classes from worst to best by
// equity against one random hand, as classOrderByMonteCarlo (in the
// tests) computes it. A sample of 1,500 deals per class leaves close
// classes in noisy order; the order is part of the bot, not a claim about
// poker.
var classOrder = [...]string{
	"32o", "42o", "72o", "62o", "63o", "53o", "42s", "32s", "52o", "43o", "73o", "82o",
	"83o", "64o", "75o", "62s", "74o", "84o", "92o", "73s", "54o", "43s", "72s", "63s",
	"93o", "65o", "52s", "83s", "82s", "53s", "95o", "85o", "76o", "64s", "65s", "T4o",
	"T2o", "54s", "94o", "92s", "75s", "74s", "86o", "84s", "T5o", "T3o", "85s", "93s",
	"J3o", "76s", "J4o", "J2o", "96o", "97s", "95s", "94s", "T4s", "T3s", "86s", "87o",
	"T2s", "T6o", "T7o", "T5s", "J3s", "J6o", "Q2o", "T8o", "87s", "97o", "T6s", "98o",
	"J5o", "J2s", "Q3o", "96s", "J4s", "J5s", "Q2s", "98s", "Q6o", "Q3s", "Q5o", "Q4o",
	"Q7s", "K2o", "Q7o", "K3o", "T7s", "Q5s", "K4o", "Q4s", "T9s", "22", "K2s", "A2o",
	"T9o", "J8s", "J8o", "J7o", "33", "J7s", "Q8o", "J6s", "Q6s", "K6o", "K3s", "Q9o",
	"T8s", "J9o", "K4s", "K5o", "A3o", "JTo", "K5s", "K7o", "Q8s", "J9s", "K8o", "A5o",
	"K6s", "Q9s", "QTo", "JTs", "QTs", "A4o", "A4s", "A2s", "44", "K7s", "A8o", "KTo",
	"K8s", "A6o", "A7o", "K9o", "QJo", "55", "A3s", "A5s", "A9o", "K9s", "KJs", "KJo",
	"A7s", "KQo", "A6s", "ATo", "KTs", "AJo", "QJs", "A9s", "A8s", "66", "ATs", "AJs",
	"AQo", "KQs", "AKo", "AQs", "AKs", "77", "99", "88", "TT", "JJ", "QQ", "KK",
	"AA",
}
