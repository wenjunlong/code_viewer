from typing import Any

import fastapi as fastapi_module
from fastapi import FastAPI


class FakeApp:
    def get(self, _path: str):  # type: ignore[no-untyped-def]
        return lambda function: function


app: Any = FastAPI()
app = FakeApp()


@app.get("/rebound")
def rebound_handler() -> str:
    return "not a FastAPI route"


fastapi_module = object()  # type: ignore[assignment]
module_rebound_app = fastapi_module.FastAPI()  # type: ignore[attr-defined]


@module_rebound_app.get("/module-rebound")
def module_rebound_handler() -> str:
    return "not a FastAPI route"
