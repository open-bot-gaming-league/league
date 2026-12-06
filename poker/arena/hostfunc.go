package arena

import (
	"fmt"
	"reflect"

	"github.com/bytecodealliance/wasmtime-go/v51"
)

// A host function given to Linker.FuncWrap is called through reflection on
// every call, which costs more than many of our functions do. defineFunc
// registers it with Linker.FuncNew instead: reflection reads its type once,
// and a closure for its exact signature unpacks the arguments on each call.

// defineFunc registers f, one of the host function signatures below.
func defineFunc(l *wasmtime.Linker, module, name string, f any) error {
	ty, err := funcType(f)
	if err != nil {
		return fmt.Errorf("%s.%s: %w", module, name, err)
	}
	call, err := unpack(f)
	if err != nil {
		return fmt.Errorf("%s.%s: %w", module, name, err)
	}
	return l.FuncNew(module, name, ty, call)
}

// funcType is the wasm type of a host function: its parameters after the
// caller, and its int32 result if it has one.
func funcType(f any) (*wasmtime.FuncType, error) {
	t := reflect.TypeOf(f)
	if t == nil || t.Kind() != reflect.Func || t.NumIn() == 0 || t.In(0) != reflect.TypeFor[*wasmtime.Caller]() {
		return nil, fmt.Errorf("not a host function: %v", t)
	}
	kind := func(t reflect.Type) (*wasmtime.ValType, error) {
		switch t {
		case reflect.TypeFor[int32]():
			return wasmtime.NewValType(wasmtime.KindI32), nil
		case reflect.TypeFor[int64]():
			return wasmtime.NewValType(wasmtime.KindI64), nil
		}
		return nil, fmt.Errorf("no wasm type for %v", t)
	}
	var params, results []*wasmtime.ValType
	for i := 1; i < t.NumIn(); i++ {
		k, err := kind(t.In(i))
		if err != nil {
			return nil, err
		}
		params = append(params, k)
	}
	for i := 0; i < t.NumOut()-1; i++ {
		k, err := kind(t.Out(i))
		if err != nil {
			return nil, err
		}
		results = append(results, k)
	}
	if t.NumOut() == 0 || t.Out(t.NumOut()-1) != reflect.TypeFor[trap]() {
		return nil, fmt.Errorf("last result is not a trap: %v", t)
	}
	return wasmtime.NewFuncType(params, results), nil
}

// unpack is the FuncNew callback for f. Each case is one signature our host
// functions use; a new signature needs a case here, and registering one
// without it fails.
func unpack(f any) (func(*wasmtime.Caller, vals) (vals, trap), error) {
	switch f := f.(type) {
	case func(*wasmtime.Caller) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return result(f(c)) }, nil
	case func(*wasmtime.Caller, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return result(f(c, a[0].I32())) }, nil
	case func(*wasmtime.Caller, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return result(f(c, a[0].I32(), a[1].I32())) }, nil
	case func(*wasmtime.Caller, int32, int64) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return result(f(c, a[0].I32(), a[1].I64())) }, nil
	case func(*wasmtime.Caller, int32, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return result(f(c, a[0].I32(), a[1].I32(), a[2].I32())) }, nil
	case func(*wasmtime.Caller, int32, int64, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return result(f(c, a[0].I32(), a[1].I64(), a[2].I32())) }, nil
	case func(*wasmtime.Caller, int32, int64, int64) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return result(f(c, a[0].I32(), a[1].I64(), a[2].I64())) }, nil
	case func(*wasmtime.Caller, int32, int32, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I32(), a[2].I32(), a[3].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int64, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I64(), a[2].I32(), a[3].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int64, int64, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I64(), a[2].I64(), a[3].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int32, int32, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I32(), a[2].I32(), a[3].I32(), a[4].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int32, int32, int64, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I32(), a[2].I32(), a[3].I64(), a[4].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int32, int32, int32, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I32(), a[2].I32(), a[3].I32(), a[4].I32(), a[5].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int32, int32, int32, int32, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I32(), a[2].I32(), a[3].I32(), a[4].I32(), a[5].I32(), a[6].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int32, int32, int32, int64, int64, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I32(), a[2].I32(), a[3].I32(), a[4].I64(), a[5].I64(), a[6].I32()))
		}, nil
	case func(*wasmtime.Caller, int32, int32, int32, int32, int32, int64, int64, int32, int32) (int32, trap):
		return func(c *wasmtime.Caller, a vals) (vals, trap) {
			return result(f(c, a[0].I32(), a[1].I32(), a[2].I32(), a[3].I32(), a[4].I32(), a[5].I64(), a[6].I64(), a[7].I32(), a[8].I32()))
		}, nil
	case func(*wasmtime.Caller, int32) trap:
		return func(c *wasmtime.Caller, a vals) (vals, trap) { return nil, f(c, a[0].I32()) }, nil
	}
	return nil, fmt.Errorf("no case for signature %T", f)
}

// vals is a host function's arguments or results.
type vals = []wasmtime.Val

func result(r int32, t trap) (vals, trap) {
	if t != nil {
		return nil, t
	}
	return vals{wasmtime.ValI32(r)}, nil
}
