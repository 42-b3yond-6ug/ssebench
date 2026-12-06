# Stack overflow when parsing a criteria string

`Criteria.parse(String)` turns a filter criteria such as `@.price < 10` into a
`Criteria`. Applications pass it criteria strings that come from their users.

A short malformed string makes it overflow the stack:

```java
import com.jayway.jsonpath.Criteria;

Criteria.parse("@[\"\",/\\"); // throws java.lang.StackOverflowError
```

The string opens a bracket with an empty quoted property and never closes the
bracket. Instead of rejecting the path, the parser recurses until the thread's
stack is exhausted, so one crafted string from a user takes down the request
that parses it. Parsing a malformed criteria must fail with an ordinary
exception, or succeed, and never overflow the stack.
