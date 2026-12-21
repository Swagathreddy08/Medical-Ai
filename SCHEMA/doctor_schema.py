from pydantic import BaseModel, ConfigDict, Field


class DoctorCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=3, max_length=100)
    specialty: str = Field(min_length=3, max_length=100)
    phone: str = Field(min_length=10, max_length=20)
    email: str | None = Field(default=None, min_length=5, max_length=200)
    hospital: str = Field(min_length=3, max_length=200)
    address: str = Field(min_length=3, max_length=300)
    available_24x7: bool = False
