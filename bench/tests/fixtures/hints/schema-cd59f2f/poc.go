package main

func main() {
	values := url.Values{"Arr.10000000000.Val": {"1"}}
	err := schema.NewDecoder().Decode(&target, values)
}
