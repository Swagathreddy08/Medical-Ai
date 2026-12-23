from pydantic import BaseModel, ConfigDict, Field


class login_request(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    phone: str = Field(min_length=10, max_length=15)
    password: str = Field(min_length=8, max_length=128)


class assistant_request(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(min_length=2, max_length=2000)
