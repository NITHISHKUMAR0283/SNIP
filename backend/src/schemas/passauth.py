from pydantic import BaseModel

class passCreate(BaseModel):
    user_id:int
    username:str
    hashed_pass:str