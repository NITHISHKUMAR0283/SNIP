from datetime import datetime , timedelta , timezone
from fastapi.security import OAuth2PasswordBearer
import jwt
from pwdlib import PasswordHash
from fastapi import Depends,HTTPException , status
import os
from pathlib import Path

JWT_SECRET_ENV = "JWT_SECRET"
Algorithm = "HS256"
Expiry = 5


password_hash = PasswordHash.recommended()
oauth_schema = OAuth2PasswordBearer(tokenUrl="login")

def _get_jwt_secret() -> str:
    secret = os.environ.get(JWT_SECRET_ENV)
    if not secret:
        env_file = Path(__file__).resolve().parents[2] / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                key, separator, value = line.partition("=")
                if separator and key.strip() == JWT_SECRET_ENV:
                    secret = value.strip().strip("\"'")
                    if secret:
                        os.environ[JWT_SECRET_ENV] = secret
                    break
    if not secret:
        raise RuntimeError(f"{JWT_SECRET_ENV} environment variable must be set")
    return secret


def hash_pass(password:str):
    return password_hash.hash(password)

def verify_pass(hashed_pass:str, plain_pass:str):
    return password_hash.verify(plain_pass,hashed_pass)

def create_access_token(data:dict):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc)+timedelta(minutes=Expiry)
    to_encode.update({"exp":expire})
    return jwt.encode(to_encode, _get_jwt_secret(), Algorithm)

def get_curr_user(token:str = Depends(oauth_schema)):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, _get_jwt_secret(), algorithms=[Algorithm])
        user_id = payload.get("sub")
        if user_id is None:
            raise credentials_exception
        return payload
    except jwt.PyJWTError:
        raise credentials_exception