from string import Formatter

from markupsafe import escape


class Notice:
    """A notice with fields in braces, such as ``Hello {account}``."""

    def __init__(self, template: str) -> None:
        self._template = template

    def fields(self) -> list[str]:
        """The fields of the template, in order."""
        return [name for _, name, _, _ in Formatter().parse(self._template) if name is not None]

    def render(self, **values: object) -> str:
        """The notice as text, with each field replaced by its value."""
        return self._template.format(**values)

    def render_html(self, **values: object) -> str:
        """The notice as an HTML paragraph."""
        return f"<p>{escape(self.render(**values))}</p>"
