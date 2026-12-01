import hmac
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from functools import wraps
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    Response,
    send_from_directory,
    session,
    url_for,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from werkzeug.middleware.proxy_fix import ProxyFix

from models import Asignatura, Estudio, User, db

load_dotenv()

app = Flask(__name__)

secret_key = os.getenv('SECRET_KEY', '').strip()
if not secret_key:
    app_env = os.getenv('APP_ENV', '').strip().lower()
    flask_env = os.getenv('FLASK_ENV', '').strip().lower()
    require_secret = os.getenv('REQUIRE_SECRET_KEY', '').strip().lower() in ('1', 'true', 'yes')
    if app_env == 'production' or flask_env == 'production' or require_secret:
        raise RuntimeError('SECRET_KEY debe configurarse en producción.')
    secret_key = secrets.token_hex(32)
    app.logger.warning('SECRET_KEY no configurada; usando clave efímera solo para desarrollo/pruebas.')
app.secret_key = secret_key

# ProxyFix: Imprescindible cuando la app se ejecuta detrás de un Reverse Proxy (como Caddy o Nginx).
# Por defecto, Flask y WSGI solo ven la conexión TCP directa (la IP local del intermediario: 192.168.1.4).
# Con ProxyFix se le indica a Werkzeug cuántos niveles de proxies de confianza existen:
# - x_for=1: Lee la cabecera 'X-Forwarded-For' y asigna a 'request.remote_addr' la IP pública real del cliente.
# - x_proto=1: Detecta si la petición original del cliente vino por HTTPS ('X-Forwarded-Proto').
# - x_host=1: Detecta el dominio real solicitado ('X-Forwarded-Host').
# - x_prefix=1: Respeta prefijos de ruta si los hay ('X-Forwarded-Prefix').
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Configuración DB
uri = os.getenv('DATABASE_URL', '').strip()
if not uri:
    if os.getenv('FLASK_TESTING', '').strip().lower() in ('1', 'true', 'yes'):
        uri = 'sqlite:///:memory:'
    else:
        raise RuntimeError('DATABASE_URL es obligatorio.')
app.config['SQLALCHEMY_DATABASE_URI'] = uri
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

engine_options = {'pool_pre_ping': True}
if not uri.startswith('sqlite:'):
    engine_options['pool_recycle'] = 1800
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = engine_options

# Configuración segura de cookies de sesión y rate limiting
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = os.getenv('SESSION_COOKIE_SECURE', 'false').strip().lower() in ('true', '1', 'yes')
app.config['RATELIMIT_ENABLED'] = os.getenv('RATELIMIT_ENABLED', 'true').strip().lower() in ('true', '1', 'yes')

# Google OAuth Config
GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID', '').strip()
GOOGLE_CLIENT_SECRET = os.getenv('GOOGLE_CLIENT_SECRET', '').strip()

# Google AdSense Config
ADSENSE_CLIENT_ID = os.getenv('ADSENSE_CLIENT_ID', '').strip()
ADSENSE_ENABLED = os.getenv('ADSENSE_ENABLED', 'true').strip().lower() in ('true', '1', 'yes')

# Variables de Administrador desde .env
ADMIN_EMAIL = os.getenv('ADMIN_EMAIL', '')
ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', '')
ADMIN_NAME = os.getenv('ADMIN_NAME', 'Administrador Sistema')

_EMAIL_REGEX = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

db.init_app(app)


# --- UTILIDADES DE SEGURIDAD, PARSEO Y RATE LIMITING ---

class InMemoryRateLimiter:
    """Limitador en memoria por ventana deslizante (thread-safe y acotado)."""

    def __init__(self, max_keys=5000):
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._buckets = {}

    def is_limited(self, key, limit, window_seconds):
        now = time.monotonic()
        with self._lock:
            if len(self._buckets) >= self._max_keys and key not in self._buckets:
                self._purge_expired(now)
                if len(self._buckets) >= self._max_keys:
                    oldest_key = next(iter(self._buckets))
                    del self._buckets[oldest_key]

            timestamps, _ = self._buckets.get(key, (None, window_seconds))
            if timestamps is None:
                timestamps = deque()
            self._buckets[key] = (timestamps, window_seconds)

            cutoff = now - window_seconds
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                return True

            timestamps.append(now)
            return False

    def _purge_expired(self, now):
        expired_keys = []
        for k, (timestamps, window_seconds) in self._buckets.items():
            cutoff = now - window_seconds
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if not timestamps:
                expired_keys.append(k)
        for k in expired_keys:
            del self._buckets[k]


_rate_limiter = InMemoryRateLimiter(max_keys=5000)


def _is_rate_limited(route_key, limit, window_seconds):
    """Comprueba si la IP actual excede el límite configurado para la ruta."""
    if not app.config.get('RATELIMIT_ENABLED', True):
        return False
    client_ip = request.remote_addr or 'unknown'
    return _rate_limiter.is_limited(f'{route_key}:{client_ip}', limit, window_seconds)


def _rate_limit_response(template_name='login.html'):
    """Devuelve respuesta HTTP 429 coherente para JSON o formulario HTML."""
    if _wants_json_response() or request.is_json:
        return jsonify({
            'ok': False,
            'status': 'error',
            'error': 'Demasiados intentos. Espera unos minutos.',
            'message': 'Demasiados intentos. Espera unos minutos.',
        }), 429
    flash('Demasiados intentos. Espera unos minutos antes de volver a intentarlo.', 'warning')
    return render_template(template_name), 429


def _sanitize_log(value):
    """Sustituye caracteres de control y saltos de línea para evitar log injection."""
    if value is None:
        return ''
    return ''.join(' ' if (ord(ch) < 32 or ord(ch) == 127) else ch for ch in str(value))


def _get_safe_next_url(candidate):
    """Valida que una redirección next sea una ruta relativa local segura."""
    if not candidate or not isinstance(candidate, str):
        return None
    candidate = candidate.strip()
    if not candidate.startswith('/') or candidate.startswith('//') or '\\' in candidate:
        return None
    parsed = urlparse(candidate)
    if parsed.scheme != '' or parsed.netloc != '':
        return None
    return candidate


def _is_truthy(val):
    """Evalúa checkboxes o flags booleanos de formularios y JSON."""
    if val is True:
        return True
    if isinstance(val, str):
        return val.strip().lower() in ('1', 'true', 'on')
    return False


def _parse_int(raw, default=None):
    """Convierte a entero devolviendo default ante valores nulos o inválidos."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _parse_float(raw, default=None):
    """Convierte a float finito devolviendo default ante valores nulos o inválidos."""
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(val):
        return default
    return val


def _calc_horas_limite(horas_totales, porcentaje):
    """Calcula el límite de horas usando Decimal y redondeo ROUND_HALF_UP a 1 decimal."""
    limite = (
        Decimal(str(horas_totales)) * Decimal(str(porcentaje)) / Decimal('100')
    ).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
    return float(limite)


def _get_csrf_token():
    """Obtiene o genera el token CSRF asociado a la sesión actual."""
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


def _wants_json_response():
    """Indica si el cliente espera una respuesta JSON (petición AJAX/Fetch)."""
    return (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in request.headers.get('Accept', '').lower()
    )


def _current_relative_url():
    """Devuelve la URL relativa actual (path + query string) para redirecciones next seguras."""
    return request.full_path if request.query_string else request.path


# --- DECORADORES Y HOOKS DE SEGURIDAD ---

def get_current_user():
    user_id = session.get('user_id')
    if not user_id:
        return None
    return db.session.get(User, user_id)


@app.before_request
def load_logged_in_user():
    if request.path.startswith('/static/') or request.path in ('/favicon.ico', '/ads.txt'):
        g.user = None
        return
    g.user = get_current_user()


@app.before_request
def protect_csrf():
    if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
        return None

    token = request.form.get('csrf_token') or request.headers.get('X-CSRFToken')
    session_token = session.get('_csrf_token')
    if (
        not isinstance(token, str)
        or not isinstance(session_token, str)
        or not token
        or not session_token
        or not hmac.compare_digest(token, session_token)
    ):
        if _wants_json_response() or request.is_json:
            return jsonify({
                'ok': False,
                'status': 'error',
                'error': 'Token CSRF inválido o expirado. Recarga la página.',
                'message': 'Token CSRF inválido o expirado. Recarga la página.',
            }), 400
        flash('La sesión del formulario expiró o es inválida. Inténtalo de nuevo.', 'danger')
        if request.endpoint == 'login':
            return render_template('login.html'), 400
        if request.endpoint == 'register':
            return render_template('register.html'), 400
        return render_template('index.html'), 400


@app.after_request
def add_cache_and_security_headers(response):
    if request.path == '/ads.txt':
        response.headers['Cache-Control'] = 'public, max-age=3600'
    elif request.path.startswith('/static/') or request.path == '/favicon.ico':
        response.headers['Cache-Control'] = 'public, max-age=86400'

    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=()'
    response.headers['Content-Security-Policy'] = "frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
    if request.is_secure:
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'

    return response


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if g.user is None:
            if _wants_json_response():
                return jsonify({'ok': False, 'error': 'Sesión expirada. Recarga la página e inicia sesión.'}), 401
            flash('Por favor inicia sesión para acceder a esta página.', 'warning')
            return redirect(url_for('login', next=_current_relative_url()))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if g.user is None:
            if _wants_json_response():
                return jsonify({'ok': False, 'error': 'Sesión expirada. Recarga la página e inicia sesión.'}), 401
            flash('Debes iniciar sesión con una cuenta de administrador.', 'warning')
            return redirect(url_for('login', next=_current_relative_url()))
        if not g.user.is_admin:
            if _wants_json_response():
                return jsonify({'ok': False, 'error': 'Acceso denegado: Se requieren permisos de administrador.'}), 403
            flash('Acceso denegado: Se requieren permisos de administrador.', 'danger')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function


@app.template_filter('fmt_num')
def fmt_num_filter(val):
    """Formatea números eliminando decimales .0 innecesarios."""
    if val is None or val == '':
        return '0'
    try:
        formatted = f"{float(val):.1f}".rstrip('0').rstrip('.')
    except (TypeError, ValueError):
        return str(val)
    if formatted in ('-0', ''):
        return '0'
    return formatted


@app.context_processor
def inject_global_context():
    return {
        'current_user': getattr(g, 'user', None),
        'google_client_id': GOOGLE_CLIENT_ID,
        'adsense_client_id': ADSENSE_CLIENT_ID,
        'adsense_enabled': ADSENSE_ENABLED,
        'admin_email': ADMIN_EMAIL,
        'current_year': datetime.now().year,
        'csrf_token': _get_csrf_token,
        'legal_holder_name': os.getenv('LEGAL_HOLDER_NAME', '').strip() or '[Nombre del Titular]',
        'legal_holder_nif': os.getenv('LEGAL_HOLDER_NIF', '').strip() or '[NIF/CIF]',
        'legal_holder_address': os.getenv('LEGAL_HOLDER_ADDRESS', '').strip() or '[Dirección Fiscal]',
        'legal_contact_email': os.getenv('LEGAL_CONTACT_EMAIL', '').strip() or '[correo@ejemplo.com]',
        'legal_jurisdiction': os.getenv('LEGAL_JURISDICTION', '').strip() or '[Ciudad, España]',
    }


def init_db_and_admin_user():
    """Crea las tablas e inicializa de forma idempotente el administrador si se configuró en entorno."""
    # Espera activa y reintentos para permitir que PostgreSQL y la red interna inicien
    max_retries = 10
    for attempt in range(1, max_retries + 1):
        try:
            db.create_all()
            break
        except Exception as err:
            if attempt == max_retries:
                print(f"❌ Error al conectar con la base de datos tras {max_retries} intentos: {err}")
                raise err
            print(f"⏳ Conectando a la base de datos (intento {attempt}/{max_retries})...")
            time.sleep(2)

    try:
        # Solo crear el administrador inicial si no existe NINGÚN administrador en la base de datos
        admin_exists = User.query.filter_by(rol='admin').first()
        if not admin_exists:
            email_raw = ADMIN_EMAIL if ADMIN_EMAIL else os.getenv('ADMIN_EMAIL', '')
            password_raw = ADMIN_PASSWORD if ADMIN_PASSWORD else os.getenv('ADMIN_PASSWORD', '')
            name_raw = ADMIN_NAME if ADMIN_NAME else os.getenv('ADMIN_NAME', 'Administrador Sistema')
            email_clean = email_raw.strip().lower()

            if email_clean and password_raw:
                existing_user = User.query.filter_by(email=email_clean).first()
                if existing_user:
                    existing_user.rol = 'admin'
                    print(f"👑 Usuario existente promovido a administrador inicial: {_sanitize_log(existing_user.email)}")
                else:
                    admin = User(
                        email=email_clean,
                        nombre=name_raw.strip() if name_raw and name_raw.strip() else 'Administrador',
                        rol='admin',
                        acepto_terminos=True,
                    )
                    admin.set_password(password_raw)
                    db.session.add(admin)
                    print(f"👑 Usuario Administrador inicial creado: {_sanitize_log(admin.email)}")
                db.session.commit()
            else:
                print("⚠️ No hay administradores registrados y no se definieron credenciales en variables de entorno.")
        else:
            print(f"✔ Administrador existente detectado en la base de datos ({_sanitize_log(admin_exists.email)}). No se crea admin local.")
    except Exception as err:
        db.session.rollback()
        admin_check = User.query.filter_by(rol='admin').first()
        if admin_check:
            print(f"✔ Administrador verificado en la base de datos ({_sanitize_log(admin_check.email)}).")
        else:
            print(f"⚠️ Error al inicializar usuario administrador: {err}")
    finally:
        try:
            db.session.remove()
            if not app.config.get('SQLALCHEMY_DATABASE_URI', '').startswith('sqlite:'):
                db.engine.dispose()
        except Exception:
            pass


# --- RUTAS DE NAVEGACIÓN Y AUTENTICACIÓN ---

@app.route('/')
def index():
    if g.user:
        if g.user.is_admin and request.args.get('view') != 'user':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('dashboard'))
    return render_template('index.html')


@app.route('/favicon.ico')
def favicon():
    return send_from_directory(os.path.join(app.root_path, 'static'), 'favicon.ico', mimetype='image/vnd.microsoft.icon')


@app.route('/ads.txt')
def ads_txt():
    if ADSENSE_CLIENT_ID:
        pub_id = ADSENSE_CLIENT_ID.replace('ca-', '')
        content = f"google.com, {pub_id}, DIRECT, f08c47fec0942fa0\n"
        return Response(content, mimetype='text/plain')
    return send_from_directory(app.root_path, 'ads.txt', mimetype='text/plain')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if g.user:
        if g.user.is_admin:
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        if _is_rate_limited('login', 10, 300):
            return _rate_limit_response('login.html')

        if not _is_truthy(request.form.get('acepto_terminos')):
            flash('Debes aceptar los Términos de Uso y la Política de Privacidad para iniciar sesión.', 'warning')
            return render_template('login.html'), 400

        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if not email or not password:
            flash('Por favor ingresa tu correo y contraseña.', 'danger')
            return render_template('login.html'), 400

        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            next_url = _get_safe_next_url(request.form.get('next') or request.args.get('next'))
            session.clear()
            _get_csrf_token()
            session['user_id'] = user.id
            print(f"[AUTH LOGIN] Sesión iniciada: {_sanitize_log(user.email)} desde IP: {_sanitize_log(request.remote_addr)}")
            flash(f'¡Bienvenido de nuevo, {user.nombre}!', 'success')
            if next_url:
                return redirect(next_url)
            if user.is_admin:
                return redirect(url_for('admin_dashboard'))
            return redirect(url_for('dashboard'))

        print(f"[AUTH FAILED] Login fallido para '{_sanitize_log(email)}' desde IP: {_sanitize_log(request.remote_addr)}")
        flash('Correo electrónico o contraseña incorrectos.', 'danger')

    return render_template('login.html')


@app.route('/register', methods=['GET', 'POST'])
def register():
    if g.user:
        if g.user.is_admin:
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        if _is_rate_limited('register', 5, 600):
            return _rate_limit_response('register.html')

        nombre = request.form.get('nombre', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        acepto_terminos = request.form.get('acepto_terminos')

        if not _is_truthy(acepto_terminos):
            flash('Debes aceptar los Términos y Condiciones y la Política de Privacidad para registrarte.', 'warning')
            return render_template('register.html'), 400

        if not nombre or not email or not password:
            flash('Todos los campos son obligatorios.', 'danger')
            return render_template('register.html'), 400

        if len(nombre) > 100:
            flash('El nombre no puede superar los 100 caracteres.', 'danger')
            return render_template('register.html'), 400

        if len(email) > 120 or not _EMAIL_REGEX.match(email):
            flash('El formato del correo electrónico no es válido o supera los 120 caracteres.', 'danger')
            return render_template('register.html'), 400

        if len(password) < 8:
            flash('La contraseña debe tener al menos 8 caracteres.', 'danger')
            return render_template('register.html'), 400

        if password != confirm_password:
            flash('Las contraseñas no coinciden.', 'danger')
            return render_template('register.html'), 400

        if User.query.filter_by(email=email).first():
            flash('Ya existe una cuenta registrada con este correo electrónico.', 'danger')
            return render_template('register.html'), 400

        # Crear nuevo usuario
        nuevo_usuario = User(
            nombre=nombre,
            email=email,
            rol='usuario',
            acepto_terminos=True,
        )
        nuevo_usuario.set_password(password)
        db.session.add(nuevo_usuario)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash('Ya existe una cuenta registrada con este correo electrónico.', 'danger')
            return render_template('register.html'), 400

        session.clear()
        _get_csrf_token()
        session['user_id'] = nuevo_usuario.id
        flash('¡Cuenta creada exitosamente! Ahora configura tu plan de estudios.', 'success')
        return redirect(url_for('setup_estudio'))

    return render_template('register.html')


def verify_google_token(token):
    """Verifica el token de Google ID (JWT) contra los servidores de autenticación de Google."""
    if not GOOGLE_CLIENT_ID or not token or not isinstance(token, str):
        return None
    try:
        resp = requests.get(
            'https://oauth2.googleapis.com/tokeninfo',
            params={'id_token': token},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
        if payload.get('aud') != GOOGLE_CLIENT_ID:
            app.logger.warning('Google OAuth audience mismatch.')
            return None
        if payload.get('iss') not in ('accounts.google.com', 'https://accounts.google.com'):
            app.logger.warning('Google OAuth issuer no válido.')
            return None
        if str(payload.get('email_verified', '')).lower() != 'true':
            app.logger.warning('Google OAuth email no verificado.')
            return None
        if not payload.get('sub') or not payload.get('email'):
            return None
        return payload
    except Exception as exc:
        app.logger.warning('Error verificando token de Google: %s', _sanitize_log(exc))
    return None


@app.route('/login/google', methods=['POST'])
def login_google():
    """Endpoint para autenticación con Google Identity Services (OAuth 2.0)."""
    if _is_rate_limited('login_google', 10, 300):
        return _rate_limit_response('login.html')

    if not GOOGLE_CLIENT_ID:
        if _wants_json_response() or request.is_json:
            return jsonify({'status': 'error', 'message': 'El acceso con Google no está configurado.'}), 503
        flash('El acceso con Google no está configurado.', 'warning')
        return redirect(url_for('login'))

    if request.is_json:
        json_data = request.get_json(silent=True)
        data = json_data if isinstance(json_data, dict) else {}
    else:
        data = request.form

    google_token = data.get('credential')
    if not google_token or not isinstance(google_token, str):
        if _wants_json_response() or request.is_json:
            return jsonify({'status': 'error', 'message': 'No se recibieron credenciales válidas de Google'}), 400
        flash('No se recibieron credenciales válidas de Google.', 'danger')
        return render_template('login.html'), 400

    if not _is_truthy(data.get('acepto_terminos')):
        if _wants_json_response() or request.is_json:
            return jsonify({'status': 'error', 'message': 'Debes aceptar los Términos de Uso y la Política de Privacidad.'}), 400
        flash('Debes aceptar los Términos de Uso y la Política de Privacidad.', 'warning')
        return render_template('login.html'), 400

    payload = verify_google_token(google_token)
    if not payload:
        if _wants_json_response() or request.is_json:
            return jsonify({'status': 'error', 'message': 'Token de Google no válido o expirado'}), 400
        flash('El token de autenticación de Google no es válido.', 'danger')
        return render_template('login.html'), 400

    email_clean = payload.get('email', '').strip().lower()
    google_sub = str(payload.get('sub', '')).strip()
    google_name = (payload.get('name') or 'Usuario Google').strip()[:100] or 'Usuario Google'
    avatar_url = payload.get('picture')
    if avatar_url and len(str(avatar_url)) > 255:
        avatar_url = None

    if not email_clean or len(email_clean) > 120 or not google_sub:
        if _wants_json_response() or request.is_json:
            return jsonify({'status': 'error', 'message': 'Token de Google con perfil incompleto'}), 400
        flash('El perfil devuelto por Google es inválido.', 'danger')
        return render_template('login.html'), 400

    user = User.query.filter_by(google_id=google_sub).first()
    if not user:
        user = User.query.filter_by(email=email_clean).first()

    if user and user.google_id and user.google_id != google_sub:
        if _wants_json_response() or request.is_json:
            return jsonify({'status': 'error', 'message': 'La cuenta está vinculada a otro identificador de Google.'}), 400
        flash('La cuenta está vinculada a otro identificador de Google.', 'danger')
        return render_template('login.html'), 400

    next_url = _get_safe_next_url(data.get('next') or request.args.get('next'))

    try:
        if not user:
            user = User(
                email=email_clean,
                nombre=google_name,
                google_id=google_sub,
                avatar_url=avatar_url,
                rol='usuario',
                acepto_terminos=True,
            )
            db.session.add(user)
            db.session.commit()
            is_new_user = True
        else:
            if not user.google_id:
                user.google_id = google_sub
            if avatar_url and not user.avatar_url:
                user.avatar_url = avatar_url
            db.session.commit()
            is_new_user = False
    except IntegrityError:
        db.session.rollback()
        if _wants_json_response() or request.is_json:
            return jsonify({'status': 'error', 'message': 'No se pudo completar el registro con Google. Inténtalo de nuevo.'}), 409
        flash('No se pudo completar el acceso con Google. Inténtalo de nuevo.', 'danger')
        return render_template('login.html'), 409

    session.clear()
    _get_csrf_token()
    session['user_id'] = user.id

    if is_new_user:
        flash(f'¡Bienvenido a Control de Faltas, {user.nombre}! Configura tu plan de estudios a continuación.', 'success')
        target_url = next_url or url_for('setup_estudio')
    else:
        print(f"[AUTH GOOGLE] Sesión iniciada con Google: {_sanitize_log(user.email)} desde IP: {_sanitize_log(request.remote_addr)}")
        flash(f'¡Bienvenido de nuevo, {user.nombre}!', 'success')
        target_url = next_url or (url_for('admin_dashboard') if user.is_admin else url_for('dashboard'))

    if _wants_json_response() or request.is_json:
        return jsonify({'status': 'success', 'redirect': target_url}), 200
    return redirect(target_url)


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    flash('Has cerrado sesión correctamente.', 'info')
    return redirect(url_for('login'))


@app.route('/cuenta/eliminar', methods=['POST'])
@login_required
def eliminar_cuenta():
    if g.user.is_admin and User.query.filter_by(rol='admin').count() <= 1:
        flash('No puedes eliminar la única cuenta de administrador del sistema.', 'warning')
        return redirect(url_for('admin_dashboard'))

    user = g.user
    db.session.delete(user)
    db.session.commit()
    session.clear()
    flash('Tu cuenta y todos tus datos han sido eliminados permanentemente.', 'info')
    return redirect(url_for('index'))


# --- RUTAS DE ESTUDIOS Y ASIGNATURAS (USUARIO) ---

def _calcular_estadisticas_estudio(asignaturas):
    """Calcula los totales globales de un estudio a partir de sus asignaturas."""
    total_asignaturas = len(asignaturas)
    total_faltas = sum(a.horas_llevo for a in asignaturas)
    total_limite = round(sum(a.horas_limite for a in asignaturas), 1)
    porcentaje_global = round((total_faltas / total_limite * 100), 1) if total_limite > 0 else 0
    return total_asignaturas, total_faltas, total_limite, porcentaje_global


def _validar_datos_asignatura(nombre, curso, max_curso, horas_totales, pct):
    """Valida los campos comunes de alta y edición de asignaturas."""
    if not nombre or len(nombre) > 120:
        return 'El nombre de la asignatura es obligatorio y no puede superar los 120 caracteres.'
    if curso is None or curso < 1 or curso > max_curso:
        return f'El curso debe estar entre 1 y {max_curso}.'
    if horas_totales is None or horas_totales < 1 or horas_totales > 5000:
        return 'Las horas totales deben ser un número entero entre 1 y 5000.'
    if pct is None or pct <= 0 or pct > 100:
        return 'El porcentaje de cálculo debe ser mayor que 0 y como máximo 100.'
    return None


@app.route('/dashboard')
@login_required
def dashboard():
    estudio = g.user.estudio_activo
    if not estudio:
        flash('Primero debes configurar lo que estás estudiando.', 'info')
        return redirect(url_for('setup_estudio'))

    asignaturas = Asignatura.query.filter_by(estudio_id=estudio.id).order_by(Asignatura.id.asc()).all()

    # Agrupar asignaturas por año/curso
    asignaturas_por_curso = {}
    for curso_num in range(1, estudio.duracion_anos + 1):
        asignaturas_por_curso[curso_num] = [
            a for a in asignaturas if a.curso == curso_num
        ]

    # Estadísticas generales del estudio
    total_asignaturas, total_faltas, total_limite, porcentaje_global = _calcular_estadisticas_estudio(asignaturas)

    return render_template(
        'dashboard.html',
        estudio=estudio,
        asignaturas_por_curso=asignaturas_por_curso,
        total_asignaturas=total_asignaturas,
        total_faltas=total_faltas,
        total_limite=total_limite,
        porcentaje_global=porcentaje_global,
    )


@app.route('/setup-estudio', methods=['GET', 'POST'])
@login_required
def setup_estudio():
    estudio = g.user.estudio_activo

    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        duracion_anos = _parse_int(request.form.get('duracion_anos'))
        porcentaje_calculo = _parse_float(request.form.get('porcentaje_calculo'))

        if not nombre or len(nombre) > 150:
            flash('Por favor indica qué estás estudiando (máximo 150 caracteres).', 'danger')
            return render_template('setup_study.html', estudio=estudio), 400

        if duracion_anos is None or duracion_anos < 1 or duracion_anos > 10:
            flash('La duración debe ser entre 1 y 10 años.', 'warning')
            return render_template('setup_study.html', estudio=estudio), 400

        if porcentaje_calculo is None or porcentaje_calculo < 1 or porcentaje_calculo > 100:
            flash('El porcentaje de cálculo debe estar entre 1% y 100%.', 'warning')
            return render_template('setup_study.html', estudio=estudio), 400

        if estudio:
            asig_superior = Asignatura.query.filter(
                Asignatura.estudio_id == estudio.id,
                Asignatura.curso > duracion_anos,
            ).first()
            if asig_superior:
                flash(
                    f'No puedes reducir la duración a {duracion_anos} años mientras existan asignaturas en cursos superiores (por ejemplo, "{asig_superior.nombre}" en {asig_superior.curso}º). Mueve o elimina esas asignaturas antes.',
                    'warning',
                )
                return render_template('setup_study.html', estudio=estudio), 400

            estudio.nombre = nombre
            estudio.duracion_anos = duracion_anos
            estudio.porcentaje_calculo = porcentaje_calculo
            flash('Plan de estudios actualizado correctamente.', 'success')
        else:
            estudio = Estudio(
                user_id=g.user.id,
                nombre=nombre,
                duracion_anos=duracion_anos,
                porcentaje_calculo=porcentaje_calculo,
                activo=True,
            )
            db.session.add(estudio)
            flash('¡Estudio configurado! Ahora añade tus asignaturas.', 'success')

        db.session.commit()
        return redirect(url_for('dashboard'))

    return render_template('setup_study.html', estudio=estudio)


@app.route('/asignaturas/nueva', methods=['POST'])
@login_required
def nueva_asignatura():
    estudio = g.user.estudio_activo
    if not estudio:
        flash('No tienes un estudio activo.', 'danger')
        return redirect(url_for('setup_estudio'))

    nombre = request.form.get('nombre', '').strip()
    curso = _parse_int(request.form.get('curso', 1))
    horas_totales = _parse_int(request.form.get('horas_totales'))
    raw_pct = request.form.get('porcentaje_calculo', '').strip()
    pct = estudio.porcentaje_calculo if not raw_pct else _parse_float(raw_pct)

    error_msg = _validar_datos_asignatura(nombre, curso, estudio.duracion_anos, horas_totales, pct)
    if error_msg:
        flash(error_msg, 'danger')
        return redirect(url_for('dashboard'))

    horas_limite = _calc_horas_limite(horas_totales, pct)

    asig = Asignatura(
        estudio_id=estudio.id,
        nombre=nombre,
        curso=curso,
        horas_totales=horas_totales,
        porcentaje_calculo=pct,
        horas_limite=horas_limite,
        horas_llevo=0,
    )
    db.session.add(asig)
    db.session.commit()

    flash(f'Asignatura "{nombre}" añadida para el curso {curso}º.', 'success')
    return redirect(url_for('dashboard'))


@app.route('/asignaturas/editar/<int:id>', methods=['POST'])
@login_required
def editar_asignatura(id):
    asig = db.get_or_404(Asignatura, id)
    if asig.estudio.user_id != g.user.id and not g.user.is_admin:
        flash('No tienes permiso para modificar esta asignatura.', 'danger')
        return redirect(url_for('dashboard'))

    nombre = request.form.get('nombre', '').strip()
    curso = _parse_int(request.form.get('curso', asig.curso))
    horas_totales = _parse_int(request.form.get('horas_totales', asig.horas_totales))
    raw_pct = request.form.get('porcentaje_calculo', '').strip()
    pct = asig.porcentaje_calculo if not raw_pct else _parse_float(raw_pct)

    error_msg = _validar_datos_asignatura(nombre, curso, asig.estudio.duracion_anos, horas_totales, pct)
    if error_msg:
        flash(error_msg, 'danger')
        return redirect(url_for('dashboard'))

    asig.nombre = nombre
    asig.curso = curso
    asig.horas_totales = horas_totales
    asig.porcentaje_calculo = pct
    asig.horas_limite = _calc_horas_limite(horas_totales, pct)
    db.session.commit()
    flash(f'Asignatura "{nombre}" actualizada correctamente.', 'success')

    return redirect(url_for('dashboard'))


@app.route('/asignaturas/eliminar/<int:id>', methods=['POST'])
@login_required
def eliminar_asignatura(id):
    asig = db.get_or_404(Asignatura, id)
    if asig.estudio.user_id != g.user.id and not g.user.is_admin:
        flash('No tienes permiso para eliminar esta asignatura.', 'danger')
        return redirect(url_for('dashboard'))

    db.session.delete(asig)
    db.session.commit()
    flash('Asignatura eliminada.', 'info')
    return redirect(url_for('dashboard'))


def _actualizar_contador_asignatura(asig_id, delta):
    """Incrementa o decrementa de forma atómica las faltas de una asignatura y devuelve JSON o redirect."""
    asig = db.session.get(Asignatura, asig_id)
    if asig is None:
        if _wants_json_response():
            return jsonify({'ok': False, 'error': 'Asignatura no encontrada.'}), 404
        abort(404)

    if asig.estudio.user_id != g.user.id and not g.user.is_admin:
        if _wants_json_response():
            return jsonify({'ok': False, 'error': 'Acción no permitida.'}), 403
        flash('Acción no permitida.', 'danger')
        return redirect(url_for('dashboard'))

    target_asig_id = asig.id
    estudio_id = asig.estudio_id

    if delta > 0:
        Asignatura.query.filter(Asignatura.id == target_asig_id).update(
            {Asignatura.horas_llevo: Asignatura.horas_llevo + delta},
            synchronize_session=False,
        )
    elif delta < 0:
        Asignatura.query.filter(Asignatura.id == target_asig_id).update(
            {
                Asignatura.horas_llevo: db.case(
                    (Asignatura.horas_llevo + delta > 0, Asignatura.horas_llevo + delta),
                    else_=0,
                )
            },
            synchronize_session=False,
        )

    db.session.commit()
    db.session.expire_all()

    if not _wants_json_response():
        return redirect(url_for('dashboard'))

    # Re-consultar en orden determinista por ID para evitar caché obsoleta tras el commit
    asignaturas = (
        Asignatura.query.filter_by(estudio_id=estudio_id)
        .order_by(Asignatura.id.asc())
        .all()
    )
    asig_actualizada = next((a for a in asignaturas if a.id == target_asig_id), None)
    if asig_actualizada is None:
        return jsonify({'ok': False, 'error': 'Asignatura no encontrada.'}), 404

    asignaturas_curso = [a for a in asignaturas if a.curso == asig_actualizada.curso]
    total_asignaturas, total_faltas, total_limite, porcentaje_global = _calcular_estadisticas_estudio(asignaturas)

    return jsonify({
        'ok': True,
        'asignatura': {
            'id': asig_actualizada.id,
            'curso': asig_actualizada.curso,
            'horas_llevo': asig_actualizada.horas_llevo,
            'horas_limite': asig_actualizada.horas_limite,
            'horas_restantes': asig_actualizada.horas_restantes,
            'porcentaje_consumido': asig_actualizada.porcentaje_consumido,
            'estado_riesgo': asig_actualizada.estado_riesgo,
        },
        'curso': {
            'numero': asig_actualizada.curso,
            'total_asignaturas': len(asignaturas_curso),
            'total_faltas': sum(a.horas_llevo for a in asignaturas_curso),
        },
        'global': {
            'total_asignaturas': total_asignaturas,
            'total_faltas': total_faltas,
            'total_limite': total_limite,
            'porcentaje_global': porcentaje_global,
        },
    }), 200


@app.route('/sumar/<int:id>', methods=['POST'])
@login_required
def sumar(id):
    return _actualizar_contador_asignatura(id, 1)


@app.route('/restar/<int:id>', methods=['POST'])
@login_required
def restar(id):
    return _actualizar_contador_asignatura(id, -1)


# --- PANEL DE ADMINISTRACIÓN ---

@app.route('/admin')
@admin_required
def admin_dashboard():
    usuarios = (
        User.query.options(selectinload(User.estudios).selectinload(Estudio.asignaturas))
        .order_by(User.creado_en.desc())
        .all()
    )
    total_usuarios = len(usuarios)
    total_estudios = Estudio.query.count()
    total_asignaturas = Asignatura.query.count()
    total_faltas_registradas = db.session.query(
        db.func.coalesce(db.func.sum(Asignatura.horas_llevo), 0)
    ).scalar()

    return render_template(
        'admin/dashboard.html',
        usuarios=usuarios,
        total_usuarios=total_usuarios,
        total_estudios=total_estudios,
        total_asignaturas=total_asignaturas,
        total_faltas_registradas=total_faltas_registradas,
    )


@app.route('/admin/usuario/<int:user_id>')
@admin_required
def admin_user_detail(user_id):
    usuario = (
        User.query.options(selectinload(User.estudios).selectinload(Estudio.asignaturas))
        .filter_by(id=user_id)
        .first_or_404()
    )
    return render_template('admin/user_detail.html', target_user=usuario)


@app.route('/admin/usuario/<int:user_id>/toggle-rol', methods=['POST'])
@admin_required
def admin_toggle_rol(user_id):
    usuario = db.get_or_404(User, user_id)
    if usuario.id == g.user.id:
        flash('No puedes cambiar tu propio rol de administrador.', 'warning')
        return redirect(url_for('admin_dashboard'))

    usuario.rol = 'usuario' if usuario.rol == 'admin' else 'admin'
    db.session.commit()
    flash(f'Rol de {usuario.nombre} cambiado a {usuario.rol}.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/usuario/<int:user_id>/eliminar', methods=['POST'])
@admin_required
def admin_eliminar_usuario(user_id):
    usuario = db.get_or_404(User, user_id)
    if usuario.id == g.user.id:
        flash('No puedes eliminar tu propia cuenta de administrador.', 'danger')
        return redirect(url_for('admin_dashboard'))

    db.session.delete(usuario)
    db.session.commit()
    flash(f'Usuario {usuario.email} y todos sus datos han sido eliminados.', 'info')
    return redirect(url_for('admin_dashboard'))


# --- PÁGINAS LEGALES Y DE CUMPLIMIENTO (RGPD / LSSI-CE) ---

@app.route('/privacidad')
def politica_privacidad():
    return render_template('legal/privacidad.html')


@app.route('/terminos')
def terminos_condiciones():
    return render_template('legal/terminos.html')


@app.route('/aviso-legal')
def aviso_legal():
    return render_template('legal/aviso_legal.html')


@app.route('/cookies')
def politica_cookies():
    return render_template('legal/cookies.html')


if __name__ == '__main__':
    with app.app_context():
        init_db_and_admin_user()

    port = int(os.getenv('PORT', 5000))
    # Si se ejecuta directamente con Python, intentamos usar un servidor WSGI de producción (Gunicorn)
    try:
        from gunicorn.app.base import BaseApplication

        class StandaloneApplication(BaseApplication):
            def __init__(self, application, options=None):
                self.options = options or {}
                self.application = application
                super().__init__()

            def load_config(self):
                for key, value in self.options.items():
                    if key in self.cfg.settings and value is not None:
                        self.cfg.set(key.lower(), value)

            def load(self):
                return self.application

        options = {
            'bind': f'0.0.0.0:{port}',
            'workers': int(os.getenv('WEB_CONCURRENCY', 2)),
            'accesslog': '-',
            'errorlog': '-',
            'capture_output': True,
            'enable_stdio_inheritance': True,
        }
        print(f"🚀 Iniciando servidor WSGI de producción (Gunicorn) en http://0.0.0.0:{port}")
        StandaloneApplication(app, options).run()
    except (ImportError, ModuleNotFoundError, AttributeError):
        print(f"ℹ️ Servidor WSGI Gunicorn no disponible. Ejecutando servidor Flask en puerto {port}...")
        app.run(host='0.0.0.0', port=port, debug=False)
