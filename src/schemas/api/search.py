from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SearchTerm = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Category = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


class HybridSearchRequest(BaseModel):
    """Bounded keyword search over indexed arXiv chunks."""

    model_config = ConfigDict(extra="forbid")

    query: SearchTerm
    size: int = Field(default=10, ge=1, le=50)
    from_: int = Field(default=0, alias="from", ge=0, le=1000)
    categories: list[Category] | None = Field(default=None, max_length=20)
    latest_papers: bool = False


class SearchHit(BaseModel):
    arxiv_id: str
    chunk_id: str
    title: str | None = None
    authors: list[str] | None = None
    abstract: str | None = None
    categories: list[str] | None = None
    published_date: str | None = None
    chunk_text: str
    section_title: str | None = None
    score: float | None = None
    highlights: dict[str, list[str]] | None = None
    source_url: str | None = None
    content_kind: Literal["pdf", "abstract"] | None = None
    offset_basis: str | None = None
    start_char: int | None = None
    end_char: int | None = None


class SearchResponse(BaseModel):
    query: str
    total: int
    hits: list[SearchHit]
    size: int
    from_: int = Field(serialization_alias="from")
    search_mode: Literal["bm25"] = "bm25"
