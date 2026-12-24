def main() -> int:
    from .updater_runtime_use import managed_application_lease
    with managed_application_lease():
        from .app import main as app_main
        return app_main()

if __name__ == "__main__":
    raise SystemExit(main())
