# A notice template can read an account's API token

Users of a service edit the templates of the notices it sends, and the service
fills them in with `Notice.render`. A field such as `{account}` stands for the
account's display name.

A template can reach further than the values it is given:

```python
notice = Notice("Hello {account.api_token}")
notice.render(account=Account("Ada", "token-5f1c"))
# "Hello token-5f1c"
```

Whoever edits a template can so read the API token of every account that gets
the notice. A field must name one of the values passed to `render` and nothing
inside it: `render` must refuse any other field with a `ValueError`.
