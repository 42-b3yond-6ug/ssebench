# Stack overflow on deeply nested input

`JSONValue.parse` and `JSONParser.parse` accept JSON from callers that do not
control it, such as an HTTP request body. Input that nests arrays or objects
deeply crashes the parser with a `StackOverflowError` instead of a
`ParseException`:

```java
StringBuilder json = new StringBuilder();
for (int i = 0; i < 100000; i++) json.append('[');
for (int i = 0; i < 100000; i++) json.append(']');

JSONValue.parseWithException(json.toString()); // java.lang.StackOverflowError
```

A few hundred kilobytes of brackets are enough. `StackOverflowError` is an
`Error`, which most callers do not catch, so one request can take down the
thread that parses it. The parser must reject such input with a
`ParseException`.
