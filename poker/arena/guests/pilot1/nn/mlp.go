package nn

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"math"
)

// The net: a linear layer from the encoding to Width, Depth residual
// blocks x + W2 gelu(W1 LayerNorm(x)) (W1 widens to 2*Width), a final
// LayerNorm and a linear layer to the menu's logits.
const (
	In    = NB + R
	Width = 512
	Depth = 4
	ffDim = 2 * Width
	lnEps = 1e-5
)

type block struct {
	lnW, lnB [Width]float32
	w1       []float32 // ffDim rows of Width
	b1       [ffDim]float32
	w2       []float32 // Width rows of ffDim
	b2       [Width]float32
}

// Net is the weights.
type Net struct {
	inT    []float32 // In rows of Width: the input layer transposed, so an input's column is contiguous
	inB    [Width]float32
	blocks [Depth]block
	lnW    [Width]float32
	lnB    [Width]float32
	out    []float32 // NActions rows of Width
	outB   [NActions]float32
}

// WeightsMagic starts a weights file.
const WeightsMagic = "OBGLNN01"

// Size is the bytes of a weights file: the magic, then float32
// little-endian, in this order: the input layer transposed (In x Width)
// and its bias; per block the LayerNorm weight and bias, W1 (2*Width x
// Width), b1, W2 (Width x 2*Width), b2; the final LayerNorm weight and
// bias; the output layer (13 x Width) and its bias.
const Size = len(WeightsMagic) + 4*(In*Width+Width+Depth*(2*Width+ffDim*Width+ffDim+Width*ffDim+Width)+2*Width+NActions*Width+NActions)

// Load reads a weights file, which must hash to sha256 want (hex).
func Load(data []byte, want string) (*Net, error) {
	if len(data) != Size {
		return nil, fmt.Errorf("nn: weights are %d bytes, want %d", len(data), Size)
	}
	sum := sha256.Sum256(data)
	if got := hex.EncodeToString(sum[:]); got != want {
		return nil, fmt.Errorf("nn: weights sha256 %s, want %s", got, want)
	}
	if string(data[:len(WeightsMagic)]) != WeightsMagic {
		return nil, errors.New("nn: not a weights file")
	}
	p := data[len(WeightsMagic):]
	next := func(n int) []float32 {
		out := make([]float32, n)
		for i := range out {
			out[i] = math.Float32frombits(binary.LittleEndian.Uint32(p[4*i:]))
		}
		p = p[4*n:]
		return out
	}
	n := &Net{}
	n.inT = next(In * Width)
	copy(n.inB[:], next(Width))
	for d := range n.blocks {
		b := &n.blocks[d]
		copy(b.lnW[:], next(Width))
		copy(b.lnB[:], next(Width))
		b.w1 = next(ffDim * Width)
		copy(b.b1[:], next(ffDim))
		b.w2 = next(Width * ffDim)
		copy(b.b2[:], next(Width))
	}
	copy(n.lnW[:], next(Width))
	copy(n.lnB[:], next(Width))
	n.out = next(NActions * Width)
	copy(n.outB[:], next(NActions))
	return n, nil
}

func layerNorm(x *[Width]float32, w, b *[Width]float32, y *[Width]float32) {
	mean := 0.0
	for _, v := range x {
		mean += float64(v)
	}
	mean /= Width
	vr := 0.0
	for _, v := range x {
		d := float64(v) - mean
		vr += d * d
	}
	vr /= Width
	inv := 1 / math.Sqrt(vr+lnEps)
	for i, v := range x {
		y[i] = float32((float64(v)-mean)*inv)*w[i] + b[i]
	}
}

func gelu(x float64) float64 { return 0.5 * x * (1 + math.Erf(x/math.Sqrt2)) }

// Logits runs the net on o.
func (n *Net) Logits(o *Obs, out *[NActions]float32) {
	var acc [Width]float64
	for i := range acc {
		acc[i] = float64(n.inB[i])
	}
	for _, one := range o.Ones[:o.N] {
		col := n.inT[int(one)*Width : (int(one)+1)*Width]
		for i, w := range col {
			acc[i] += float64(w)
		}
	}
	for j, r := range o.Reals {
		if r == 0 {
			continue
		}
		col := n.inT[(NB+j)*Width : (NB+j+1)*Width]
		for i, w := range col {
			acc[i] += float64(w) * float64(r)
		}
	}
	var x, y [Width]float32
	for i := range x {
		x[i] = float32(acc[i])
	}
	var hid [ffDim]float32
	for d := range n.blocks {
		b := &n.blocks[d]
		layerNorm(&x, &b.lnW, &b.lnB, &y)
		for k := range hid {
			hid[k] = float32(gelu(float64(b.b1[k]) + dot(b.w1[k*Width:(k+1)*Width], y[:])))
		}
		for i := range x {
			x[i] += float32(float64(b.b2[i]) + dot(b.w2[i*ffDim:(i+1)*ffDim], hid[:]))
		}
	}
	layerNorm(&x, &n.lnW, &n.lnB, &y)
	for a := range out {
		row := n.out[a*Width : (a+1)*Width]
		s := float64(n.outB[a])
		for i, w := range row {
			s += float64(w) * float64(y[i])
		}
		out[a] = float32(s)
	}
}

// dot is the dot product of two equal-length vectors: float32 products
// in eight float32 lanes, the lanes summed in float64.
func dot(a, b []float32) float64 {
	b = b[:len(a)]
	var s0, s1, s2, s3, s4, s5, s6, s7 float32
	i := 0
	for ; i+8 <= len(a); i += 8 {
		aa, bb := a[i:i+8:i+8], b[i:i+8:i+8]
		s0 += aa[0] * bb[0]
		s1 += aa[1] * bb[1]
		s2 += aa[2] * bb[2]
		s3 += aa[3] * bb[3]
		s4 += aa[4] * bb[4]
		s5 += aa[5] * bb[5]
		s6 += aa[6] * bb[6]
		s7 += aa[7] * bb[7]
	}
	s := ((float64(s0) + float64(s1)) + (float64(s2) + float64(s3))) + ((float64(s4) + float64(s5)) + (float64(s6) + float64(s7)))
	for ; i < len(a); i++ {
		s += float64(a[i]) * float64(b[i])
	}
	return s
}
