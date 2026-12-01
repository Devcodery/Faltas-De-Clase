"""Script idempotente para inicializar tablas y usuario administrador inicial."""

from app import app, init_db_and_admin_user


if __name__ == '__main__':
    with app.app_context():
        init_db_and_admin_user()
