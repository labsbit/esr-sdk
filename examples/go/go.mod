module example

go 1.22

require github.com/labsbit/esr-sdk/go v0.0.0

// Inside this repository the library is taken from the checkout. In your own
// project, drop this line and `go get` the module by tag (see go/README.md).
replace github.com/labsbit/esr-sdk/go => ../../go
