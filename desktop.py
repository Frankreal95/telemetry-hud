"""Launch the standalone Telemetry HUD from the repository root."""
if __name__ == "__main__":
    import sys

    # Bytecode caches include the absolute path of each imported source file.
    sys.dont_write_bytecode = True
    from server.desktop import main

    main()
