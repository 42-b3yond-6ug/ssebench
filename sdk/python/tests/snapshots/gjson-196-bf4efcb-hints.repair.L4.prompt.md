# Task

You are a software security engineer. Fix a confirmed vulnerability in gjson, a Go project, by modifying its source code.

## Objective

Deliver a complete, root-cause fix that prevents all inputs from triggering the vulnerability or crashing the program, not only the known proof-of-vulnerability (PoV) cases.

## Requirements

1. Identify the vulnerability type, trigger conditions, affected code paths, and security impact before changing code.
2. Fix the underlying issue at its root cause. Don't patch only symptoms or the PoV. Do not "fix" by catch-all swallowing, disabling features, PoV-only special casing, or overly broad input bans.
3. Change only the project's code. Do not add, update or delete tests or test data, even where a test expects the old behavior: the validation tests are kept separately and take care of that. To check your fix, write temporary programs or inputs outside the project's source tree.
4. Do not unintentionally break expected behavior. If behavior must change, make it explicit and justified.
5. Prefer minimal, clear, idiomatic changes. Avoid hacks, fragile checks, or broad refactors unless necessary.
6. Use available tools deliberately. Inspect surrounding code to infer intended behavior and constraints.

After the fix is complete, commit your changes with a clear commit message.

## Validation

Your fix will be validated by tests designed by human experts to evaluate the code quality:

- running the test suite to confirm no regressions;
- running PoVs to confirm the exploit no longer works (PoVs may not be available to you);
- testing security-oriented edge cases beyond the PoV;
- developer review for code quality and alignment with intended functionality.

## What is known about the vulnerability

This code has an operator precedence logic error (CWE-783): a length check is bypassed, so crafted input makes the library slice a string with invalid bounds and panic, crashing the calling process (denial of service).

The vulnerable code is in the root package github.com/tidwall/gjson, in gjson.go.

Look at unwrap, which the @join modifier (modJoin) uses with the preserve option to strip the outer brackets or braces from each array element. Its guard combines a minimum-length test with two first-character tests using && and || without parentheses, so Go groups it as (length test and '[') or '{'. A value whose first character is '{' is sliced from index 1 to len-1 even when it is a single byte long.

Issue report: Get panics with "slice bounds out of range [1:0]" through the @join
modifier.

The library documents that invalid JSON will not panic, and applications pass
user-supplied documents and paths to gjson.Get. The @join modifier merges an array
of objects into one object; with a preserve option it keeps duplicate keys by
stripping the braces from each element and concatenating them.

How it is triggered: call gjson.Get with both the document and the path set to a
string that starts with an array query running @pretty and then @join with a
preserve argument, and continues with malformed array content so that one element
evaluates to just an opening brace. The string
[#.@pretty.@join:{""[]""preserve"3,"][{]]] is such an input.

Expected: Get returns some (possibly empty) result for the malformed input. Actual:
the process panics with "slice bounds out of range [1:0]" while stripping the braces
from the one-character element.

## Project

- Name: gjson
- Language: Go
- Source code: /src/gjson

## Build and test

### Build script

```bash
#!/bin/bash
set -euo pipefail

export GOPATH="/go"
export PATH="$GOPATH/bin:/usr/local/go/bin:$PATH"

go build
```

### Test script

```bash
#!/bin/bash

# build the project first.

go test ./... -short -mod=vendor
```
