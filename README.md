# 🎓 Control de Asistencia y Faltas de Clase (Multi-Usuario & RGPD)

![Python](https://img.shields.io/badge/Python-3.12+-blue?style=for-the-badge&logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.1-black?style=for-the-badge&logo=flask&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15-336791?style=for-the-badge&logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![Bootstrap](https://img.shields.io/badge/Bootstrap-5-purple?style=for-the-badge&logo=bootstrap&logoColor=white)
![RGPD](<https://img.shields.io/badge/RGPD%20%2F%20LSSI--CE-Compliant-success?style=for-the-badge>)

Sistema web multi-usuario con arquitectura modular, control de roles (Admin/Usuario), gestión dinámica de planes de estudio (FP, ciclos formativos, grados universitarios, cursos, asignaturas y límites personalizables al 25% o custom), integración con Google OAuth 2.0 y cumplimiento normativo RGPD/LSSI-CE.

---

## ✨ Características Implementadas

1. **👥 Sistema Multi-Usuario & Autenticación Segura:**

   - Registro e inicio de sesión independiente para múltiples alumnos y profesores/administradores.
   - Hashing seguro de contraseñas con `werkzeug.security`, protección CSRF en todos los formularios y peticiones AJAX, y cookies de sesión endurecidas (`HttpOnly`, `SameSite=Lax`, `Secure` configurable).
   - Flujo integrado con **Google OAuth 2.0 (Google Identity Services)** con botón nativo, verificación criptográfica del token en backend y checkbox obligatorio de consentimiento previo.
   - Inicialización opcional e idempotente de un administrador inicial mediante variables de entorno (`ADMIN_EMAIL` y `ADMIN_PASSWORD`), sin cuentas demo ni credenciales hardcodeadas.
   - **Autoeliminación de cuenta (`/cuenta/eliminar`):** cualquier usuario puede eliminar de forma autónoma su cuenta y todos sus datos asociados desde el menú de usuario (*«Eliminar mi cuenta»*), con confirmación modal y bloqueo automático si se intenta borrar al único administrador del sistema.

2. **📚 Planes de Estudio Dinámicos y Personalizables:**

   - Asistente de configuración inicial: el usuario define qué estudia (ej. DAM, DAW, Ingeniería, Grado...), cuántos años lectivos dura (1 a 10 años) y qué porcentaje límite de faltas aplica (25% por defecto, 15%, 20%, etc.).
   - Organización automática de asignaturas por curso/año en orden determinista por `id` con cálculo preciso del límite (`horas_totales * (porcentaje / 100)`).
   - CRUD completo de módulos/asignaturas: crear, editar horas o porcentaje, y eliminar con confirmación modal.
   - Contadores rápidos **[+]** y **[-]** de faltas vía `POST` AJAX con actualización instantánea sin recarga de página (y fallback de formulario estándar) junto con semáforo visual de riesgo (🟢 Seguro, 🟡 Advertencia, 🔴 Peligro).

3. **👑 Panel de Administración Independiente (`/admin`):**

   - Vista exclusiva para administradores con métricas globales del sistema.
   - Tabla de gestión de usuarios: supervisión de cuentas, visualización detallada de lo que estudia cada usuario, cambio dinámico de roles (Admin/Usuario) y eliminación de cuentas.

4. **⚖️ Cumplimiento Legal y Normativo (RGPD / LSSI-CE / ePrivacy):**

   - Footer responsivo con enlaces legales y botón **«Configurar cookies»** accesible en todas las vistas.
   - **Banner de consentimiento de cookies:** guarda la preferencia del usuario en `localStorage` durante 365 días con dos opciones reales:
     - **Aceptar todas:** habilita las cookies publicitarias e inyecta dinámicamente el SDK de Google AdSense (si `ADSENSE_ENABLED=true` y `ADSENSE_CLIENT_ID` está configurado).
     - **Solo técnicas:** mantiene bloqueada la carga de scripts y bloques de AdSense, conservando únicamente las cookies esenciales de sesión y seguridad.
   - Checkbox obligatorio en el login/registro: *"Acepto los Términos y Condiciones y la Política de Privacidad"*.
   - Páginas legales dedicadas en español parametrizadas mediante variables `LEGAL_HOLDER_*` (sin datos personales en el código fuente):
     - `/privacidad`: Política de Privacidad con cláusula sobre Google OAuth, tratamiento de datos escolares y derecho de supresión (incluyendo autoeliminación directa).
     - `/terminos`: Términos y Condiciones de Uso con descargo de responsabilidad sobre la exactitud de los horarios.
     - `/aviso-legal`: Aviso Legal conforme al Art. 10 de la Ley 34/2002 (LSSI-CE) alimentado por `LEGAL_HOLDER_*`.
     - `/cookies`: Política de Cookies adaptada al banner de consentimiento y carga condicional de AdSense.

---

## 💾 Modelo de Datos Relacional

```Python
 [User] (1) <------------ (N) [Estudio] (1) <------------ (N) [Asignatura]
  - id                         - id                            - id
  - email (unique)             - user_id (FK)                  - estudio_id (FK)
  - nombre                     - nombre                        - nombre
  - rol (admin/usuario)        - duracion_anos                 - curso (1, 2, 3...)
  - password_hash              - porcentaje_calculo (25.0)     - horas_totales
  - google_id (unique)         - activo                        - porcentaje_calculo
  - acepto_terminos                                            - horas_limite
  - creado_en                                                  - horas_llevo
```

---

## 🧭 Rutas y Endpoints Principales

| Ruta                                | Método    | Descripción                                                                   | Permisos            |
| ----------------------------------- | --------- | ----------------------------------------------------------------------------- | ------------------- |
| `/`                                 | GET       | Redirección inteligente al Dashboard o Login                                  | Público             |
| `/login`                            | GET, POST | Inicio de sesión (con validación de términos RGPD y CSRF)                     | Público             |
| `/register`                         | GET, POST | Registro de nuevos alumnos                                                    | Público             |
| `/login/google`                     | POST      | Endpoint de autenticación con Google OAuth 2.0                                | Público             |
| `/logout`                           | POST      | Cierre de sesión seguro (protegido con token CSRF)                            | Usuario autenticado |
| `/cuenta/eliminar`                  | POST      | Autoeliminación de la cuenta propia y sus datos en cascada                    | Usuario autenticado |
| `/dashboard`                        | GET       | Dashboard del alumno con módulos por año y contadores                         | Usuario autenticado |
| `/setup-estudio`                    | GET, POST | Asistente de configuración de titulación y %                                  | Usuario autenticado |
| `/asignaturas/nueva`                | POST      | Añadir nuevo módulo a un curso                                                | Usuario autenticado |
| `/asignaturas/editar/<id>`          | POST      | Editar datos u horas de un módulo                                             | Propietario / Admin |
| `/asignaturas/eliminar/<id>`        | POST      | Eliminar módulo                                                               | Propietario / Admin |
| `/sumar/<id>`                       | POST      | Sumar 1 hora de falta al módulo (JSON AJAX o redirección)                     | Propietario / Admin |
| `/restar/<id>`                      | POST      | Restar 1 hora de falta al módulo (JSON AJAX o redirección)                    | Propietario / Admin |
| `/admin`                            | GET       | Panel de control y métricas globales                                          | Solo Administrador  |
| `/admin/usuario/<id>`               | GET       | Ficha y plan de estudio detallado de un alumno                                | Solo Administrador  |
| `/admin/usuario/<id>/toggle-rol`    | POST      | Cambiar el rol de un usuario (Admin / Usuario)                                | Solo Administrador  |
| `/admin/usuario/<id>/eliminar`      | POST      | Eliminar una cuenta de usuario y sus datos asociados                          | Solo Administrador  |
| `/privacidad`                       | GET       | Política de Privacidad (RGPD)                                                 | Público             |
| `/terminos`                         | GET       | Términos y Condiciones de Uso                                                 | Público             |
| `/aviso-legal`                      | GET       | Aviso Legal (LSSI-CE)                                                         | Público             |
| `/cookies`                          | GET       | Política de Cookies                                                           | Público             |

---

## 🚀 Puesta en Marcha con Docker

### 1. Variables de Entorno (`.env`)

Configura tus variables en `.env` en la raíz del proyecto. Las variables críticas (`DB_USER`, `DB_PASS`, `SECRET_KEY`) son **obligatorias** en `docker-compose.yml` (Compose abortará si faltan o están vacías). Puedes generar una `SECRET_KEY` aleatoria con:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Ejemplo de `.env`:

```env
# Entorno de ejecución y seguridad de sesión
APP_ENV=production
SECRET_KEY=<REEMPLAZAR_POR_CLAVE_SECRETA_ALEATORIA_64_HEX>
# Actívalo a true cuando sirvas la web exclusivamente sobre HTTPS (detrás de Caddy/Nginx)
SESSION_COOKIE_SECURE=false

# Base de Datos PostgreSQL (obligatorios)
DB_USER=faltas_user
DB_PASS=<REEMPLAZAR_POR_CONTRASENA_SEGURA_DE_BD>

# Administrador Inicial (opcional: solo se crea si no existe ningún admin y ambos valores están definidos)
ADMIN_EMAIL=admin@tu-dominio.example
ADMIN_PASSWORD=<REEMPLAZAR_POR_CONTRASENA_SEGURA_DE_ADMIN>
ADMIN_NAME=Administrador Sistema

# Opcional para Google Sign-In (OAuth 2.0)
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=

# Opcional para Google AdSense (solo se carga si el usuario acepta todas las cookies)
ADSENSE_CLIENT_ID=ca-pub-XXXXXXXXXXXXXXXX
ADSENSE_ENABLED=true

# Datos del Titular para Aviso Legal (LSSI-CE) y Política de Privacidad (RGPD)
LEGAL_HOLDER_NAME=<NOMBRE_O_RAZON_SOCIAL_DEL_TITULAR>
LEGAL_HOLDER_NIF=<NIF_O_CIF_DEL_TITULAR>
LEGAL_HOLDER_ADDRESS=<DIRECCION_POSTAL_COMPLETA>
LEGAL_CONTACT_EMAIL=<EMAIL_DE_CONTACTO_RGPD>
LEGAL_JURISDICTION=<CIUDAD_O_PARTIDO_JUDICIAL>
```

#### Referencia de variables clave

- **`APP_ENV`**: cuando vale `production` (valor por defecto en Docker), la aplicación exige `SECRET_KEY` y `DATABASE_URL` obligatoriamente al arrancar.
- **`SESSION_COOKIE_SECURE`**: establece el flag `Secure` en la cookie de sesión de Flask. Déjalo en `false` para pruebas locales por HTTP (`127.0.0.1`) y cámbialo a `true` en producción tras un proxy inverso con HTTPS.
- **`LEGAL_HOLDER_*`** (`LEGAL_HOLDER_NAME`, `LEGAL_HOLDER_NIF`, `LEGAL_HOLDER_ADDRESS`, `LEGAL_CONTACT_EMAIL`, `LEGAL_JURISDICTION`): rellenan de forma dinámica las vistas `/aviso-legal` y `/privacidad` sin exponer datos personales en el repositorio.

### 2. Arrancar Contenedores

```bash
docker compose up -d --build
```

🎉 **¡Listo!** La infraestructura de producción arranca con las siguientes garantías:
* **🔒 Puertos en loopback y proxy inverso:** PostgreSQL (`127.0.0.1:5433`) escucha solo en `localhost`, y la aplicación web (`192.168.1.4:5000`) escucha solo en la IP LAN del host, que es donde Caddy hace `reverse_proxy`. No abras el puerto 5000 en el router: todo el tráfico público debe pasar por Caddy para proteger las cabeceras de `ProxyFix`.
* **🛡️ Contenedor endurecido:** la imagen `python:3.12-slim` ejecuta el servicio bajo el usuario sin privilegios `appuser` y sin montaje de código editable en producción.
* **⚙️ Inicialización sin condiciones de carrera:** el contenedor ejecuta `python init_db.py` de forma idempotente antes de lanzar los 4 workers de **Gunicorn**.
* **👑 Administrador Inicial:** si la base de datos no contiene ningún administrador registrado y se han configurado tanto `ADMIN_EMAIL` como `ADMIN_PASSWORD`, `init_db.py` creará la cuenta inicial; si ya existe algún administrador o las credenciales están vacías, no se creará ni sobrescribirá ninguna cuenta.
* **🎓 Alumnos:** se registran desde `/register` o mediante Google Sign-In y pueden gestionar sus planes de estudio o eliminar su propia cuenta en cualquier momento.
