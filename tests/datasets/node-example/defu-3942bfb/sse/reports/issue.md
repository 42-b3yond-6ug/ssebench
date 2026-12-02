# Prototype pollution through a `__proto__` key in the input

`defu(object, ...defaults)` fills the missing properties of `object` from the
defaults. It is commonly called with input that the caller does not control,
such as a parsed JSON request body, as `object`.

A `__proto__` key in that input overrides the defaults:

```js
import { defu } from "defu";

const input = JSON.parse('{"__proto__":{"isAdmin":true}}');
const options = defu(input, { isAdmin: false });

console.log(options.isAdmin); // true, expected false
```

The guard that skips `__proto__` keys does not stop this: properties under
`__proto__` in the input end up in the merged result and take precedence over
the default values. Merging untrusted input must never change a default
through `__proto__`.
