# A name can reach files outside the store

`FileStore` keeps files under one root directory, and its documentation says
that a name never refers to a file outside that root. Services pass it names
from their users, such as the file name of an upload.

A name with `..` in it reads a file outside the root:

```java
FileStore store = new FileStore(Path.of("/srv/data/store"));
store.read("../secret.txt"); // returns the contents of /srv/data/secret.txt
```

`write` accepts the same names, so it can also create or overwrite files
outside the root. Such a name must be rejected with an
`IllegalArgumentException`, as an absolute name already is.
