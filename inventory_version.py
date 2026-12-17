"""Single source for the application title, release paths and Windows metadata."""
APP_NAME = '库存管理'
APP_VERSION = '1.5.2'
APP_TITLE = f'{APP_NAME} v{APP_VERSION}'
WINDOWS_VERSION = tuple(int(part) for part in APP_VERSION.split('.')) + (0,)
