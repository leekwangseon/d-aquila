"""Start the web server on the address that the settings name. The container runs this."""

import uvicorn

from backend.d_aquila import app
from backend.mode import MODE


if __name__ == "__main__":
    uvicorn.run(app, host=MODE.bind, port=8000)
