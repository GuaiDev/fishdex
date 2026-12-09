"""Validated tester feedback submitted by a signed-in angler."""

from typing import Annotated

from pydantic import BaseModel, StringConstraints


class FeedbackRequest(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    page: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    request_id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = (
        None
    )
