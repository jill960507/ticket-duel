def pytest_addoption(parser):
    parser.addoption("--backend", required=True, choices=["django", "rust"], help="which server to start")
