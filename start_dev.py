"""沿用同一组隔离入口，启用源码热重载。"""

from start_app import main


if __name__ == "__main__":
    main(reload=True)
