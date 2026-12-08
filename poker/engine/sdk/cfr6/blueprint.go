package cfr6

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"sort"
)

// AbstractionID names the abstraction (key.go, buckets.go, act.go). A
// blueprint trained on one is refused by code built with another: bump it
// whenever a change moves any state to a different key or size.
const AbstractionID = "cfr6-v2"

// The blueprint file (little-endian):
//
//	bytes 0-7   magic "CFR6BP01"
//	bytes 8-11  length of the JSON header
//	then        the JSON header (Header)
//	then        Infosets uint64 keys, ascending
//	then        Infosets x NumActions bytes: probability x 255, each
//	            infoset's bytes summing to 255
const bpMagic = "CFR6BP01"

// Header says what the bytes are.
type Header struct {
	Abstraction string `json:"abstraction"`
	Infosets    int    `json:"infosets"`
	Iterations  int64  `json:"iterations"`
	Seed        uint64 `json:"seed"`
	MinVisits   uint32 `json:"min_visits"`
}

// Blueprint is a trained strategy, looked up by infoset key.
type Blueprint struct {
	Header Header
	keys   []uint64
	probs  []uint8
}

// EncodeBlueprint is the file for keys (ascending, distinct) and their
// probabilities (NumActions bytes each).
func EncodeBlueprint(h Header, keys []uint64, probs []uint8) ([]byte, error) {
	if len(probs) != len(keys)*NumActions {
		return nil, errors.New("cfr6: keys and probabilities disagree in number")
	}
	for i := 1; i < len(keys); i++ {
		if keys[i] <= keys[i-1] {
			return nil, errors.New("cfr6: keys not ascending and distinct")
		}
	}
	h.Abstraction, h.Infosets = AbstractionID, len(keys)
	js, err := json.Marshal(h)
	if err != nil {
		return nil, err
	}
	out := make([]byte, 0, 12+len(js)+9*len(keys)+len(probs))
	out = append(out, bpMagic...)
	out = binary.LittleEndian.AppendUint32(out, uint32(len(js)))
	out = append(out, js...)
	for _, k := range keys {
		out = binary.LittleEndian.AppendUint64(out, k)
	}
	return append(out, probs...), nil
}

// ParseBlueprint reads a blueprint file's bytes.
func ParseBlueprint(b []byte) (*Blueprint, error) {
	if len(b) < 12 || string(b[:8]) != bpMagic {
		return nil, errors.New("cfr6: not a blueprint file")
	}
	hl := int(binary.LittleEndian.Uint32(b[8:]))
	if 12+hl > len(b) {
		return nil, errors.New("cfr6: blueprint header runs past the file")
	}
	var h Header
	if err := json.Unmarshal(b[12:12+hl], &h); err != nil {
		return nil, fmt.Errorf("cfr6: blueprint header: %w", err)
	}
	if h.Abstraction != AbstractionID {
		return nil, fmt.Errorf("cfr6: blueprint is for abstraction %q, this bot plays %q", h.Abstraction, AbstractionID)
	}
	body := b[12+hl:]
	if h.Infosets < 0 || len(body) != h.Infosets*(8+NumActions) {
		return nil, fmt.Errorf("cfr6: blueprint body is %d bytes, %d infosets need %d", len(body), h.Infosets, h.Infosets*(8+NumActions))
	}
	bp := &Blueprint{Header: h, keys: make([]uint64, h.Infosets), probs: make([]uint8, h.Infosets*NumActions)}
	for i := range bp.keys {
		bp.keys[i] = binary.LittleEndian.Uint64(body[8*i:])
		if i > 0 && bp.keys[i] <= bp.keys[i-1] {
			return nil, errors.New("cfr6: blueprint keys not ascending")
		}
	}
	copy(bp.probs, body[8*h.Infosets:])
	return bp, nil
}

// Probs is key's strategy, and whether the blueprint has it.
func (bp *Blueprint) Probs(key uint64) (p [NumActions]uint8, ok bool) {
	i := sort.Search(len(bp.keys), func(i int) bool { return bp.keys[i] >= key })
	if i == len(bp.keys) || bp.keys[i] != key {
		return p, false
	}
	copy(p[:], bp.probs[i*NumActions:])
	return p, true
}

// Quantize turns a distribution into bytes summing to 255 (largest
// remainder), or ok=false when it sums to zero.
func Quantize(p [NumActions]float64) (q [NumActions]uint8, ok bool) {
	total := 0.0
	for _, x := range p {
		total += math.Max(x, 0)
	}
	if total <= 0 {
		return q, false
	}
	var rem [NumActions]float64
	left := 255
	for a, x := range p {
		v := math.Max(x, 0) / total * 255
		q[a] = uint8(math.Floor(v))
		rem[a] = v - math.Floor(v)
		left -= int(q[a])
	}
	for ; left > 0; left-- {
		best := 0
		for a := range rem {
			if rem[a] > rem[best] {
				best = a
			}
		}
		q[best]++
		rem[best] = -1
	}
	return q, true
}
