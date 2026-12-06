package arena

import (
	"reflect"
	"slices"
	"testing"

	"github.com/bytecodealliance/wasmtime-go/v51"
)

// hostFuncs is every function defineImports registers, by name.
func hostFuncs() map[string]any {
	fs := map[string]any{"obgl.rand": func(c *wasmtime.Caller, dst, n int32) (int32, trap) { return 0, nil }}
	for name, f := range wasiFuncs {
		fs[name] = f
	}
	return fs
}

func TestDefineImportsRegistersEveryFunction(t *testing.T) {
	l := wasmtime.NewLinker(wasmtime.NewEngine())
	if err := defineImports(l); err != nil {
		t.Fatal(err)
	}
}

// Each host function's callback hands it the wasm arguments in order, and
// hands back its result or its trap.
func TestUnpackPassesArgumentsInOrder(t *testing.T) {
	for name, f := range hostFuncs() {
		ft := reflect.TypeOf(f)
		var got []any
		stop := wasmtime.NewTrap("stop")
		stand := reflect.MakeFunc(ft, func(in []reflect.Value) []reflect.Value {
			for _, v := range in[1:] {
				got = append(got, v.Interface())
			}
			if ft.NumOut() == 1 {
				return []reflect.Value{reflect.ValueOf(stop)}
			}
			return []reflect.Value{reflect.ValueOf(int32(len(got))), reflect.Zero(ft.Out(1))}
		})
		call, err := unpack(stand.Interface())
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		var args vals
		var want []any
		for i := 1; i < ft.NumIn(); i++ {
			if ft.In(i).Kind() == reflect.Int64 {
				args, want = append(args, wasmtime.ValI64(1<<40+int64(i))), append(want, 1<<40+int64(i))
			} else {
				args, want = append(args, wasmtime.ValI32(100+int32(i))), append(want, 100+int32(i))
			}
		}
		res, tr := call(nil, args)
		if !slices.Equal(got, want) {
			t.Errorf("%s: called with %v, want %v", name, got, want)
		}
		if ft.NumOut() == 1 {
			if tr != stop || res != nil {
				t.Errorf("%s: returned %v, %v; want only its trap", name, res, tr)
			}
		} else if tr != nil || len(res) != 1 || res[0].I32() != int32(len(want)) {
			t.Errorf("%s: returned %v, %v; want [%d]", name, res, tr, len(want))
		}
	}
}

func TestUnpackPassesATrapBack(t *testing.T) {
	stop := wasmtime.NewTrap("stop")
	call, err := unpack(func(c *wasmtime.Caller, a int32) (int32, trap) { return 7, stop })
	if err != nil {
		t.Fatal(err)
	}
	if res, tr := call(nil, vals{wasmtime.ValI32(1)}); tr != stop || res != nil {
		t.Errorf("returned %v, %v; want only the trap", res, tr)
	}
}

func TestDefineFuncRefusesASignatureWithoutACase(t *testing.T) {
	l := wasmtime.NewLinker(wasmtime.NewEngine())
	for _, f := range []any{
		func(c *wasmtime.Caller, a, b, c2, d, e int64) (int32, trap) { return 0, nil },
		func(c *wasmtime.Caller, a float32) (int32, trap) { return 0, nil },
		func(a int32) (int32, trap) { return 0, nil },
		func(c *wasmtime.Caller, a int32) int32 { return 0 },
		42,
	} {
		if err := defineFunc(l, "m", "f", f); err == nil {
			t.Errorf("%T registered", f)
		}
	}
}
