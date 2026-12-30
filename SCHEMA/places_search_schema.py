from pydantic import BaseModel, ConfigDict, Field


class PlacesSearchRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    location: str = Field(min_length=2, max_length=100)
