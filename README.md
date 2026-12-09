# AG-PUB · Agente Publicador de Instagram (Sección 02 - Equipo 06)

Servicio especialista encargado del **Paso 7** dentro del ecosistema multi-agente *Retail Content Factory*. Recibe piezas visuales y textuales previamente aprobadas por el Auditor (`AG-AUD`) a través del Orquestador (`AG-ORQ`) y ejecuta su publicación en Instagram mediante la **Instagram Graph API**, garantizando trazabilidad e idempotencia en SQLite.

## Endpoints Disponibles

* **`GET /health`**: Verifica el estado operativo del servicio y la configuración de credenciales de Meta (responde HTTP 200 OK).
* **`POST /invoke`**: Valida la aprobación de auditoría (`veredicto: "APROBADO"`, `approval_id` y `content_hash`), verifica la accesibilidad HTTPS de la imagen y el límite de 2.200 caracteres, y publica el contenido en modo `dry_run` (simulación) o `real` (Instagram Graph API).

## Instalación y Ejecución Local

1. Instalar las dependencias del proyecto:
   ```bash
   pip install -r requirements.txt
   ```
2. Configurar las variables de entorno tomando como base `.env.example` y creando un archivo `.env` con las credenciales reales:
   * `IG_USER_ID`: ID numérico de la cuenta profesional de Instagram.
   * `IG_ACCESS_TOKEN`: Token de acceso de larga duración de Meta Graph API.
   * `GRAPH_API_VERSION`: Versión de la API de Meta (`v21.0`).

3. Iniciar el servidor con Uvicorn:
   ```bash
   uvicorn main:app --reload --port 8006
   ```

## Controles de Seguridad y Trazabilidad

* **Bloqueo sin auditoría:** Rechaza cualquier solicitud que no cuente con aprobación válida emitida por `AG-AUD`.
* **Idempotencia:** Registra cada ejecución en la base de datos local `publicaciones_agpub.db` (SQLite) indexada por `execution_id` para evitar publicaciones duplicadas ante reintentos.
