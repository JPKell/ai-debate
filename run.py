"""Launch the suite backend locally; production uses the same entry point through Docker."""

import uvicorn

from app.suite.settings import Settings

if __name__ == "__main__":
    uvicorn.run("app.suite.main:app", host="127.0.0.1", port=Settings().port)
