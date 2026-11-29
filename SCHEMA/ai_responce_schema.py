from pydantic import BaseModel
enum=["valid","needs_clarification","out_of_scope"]
class Geminiresponce(BaseModel):  
    Is_heathcare_related: bool 
    is_clear :bool
    status :enum
    understood_concern:	str
    missing_information : list
    clarification_questions:list
    suggested_specialties:list