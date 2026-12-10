from  fastapi import FastAPI

app = FastAPI()

@app.get("/")
def home():
    return "Api is running successfully"

