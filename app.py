"""Local production entry point for the intracardiac EGM Web application."""

import uvicorn


def main() -> None:
    # Step 1. Serve the API and the compiled interface on the local machine.
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
