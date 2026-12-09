import os
import time
import sqlite3
from datetime import datetime, timezone
from typing import Optional, Dict, Any
import requests
from fastapi import FastAPI
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(title="AG-PUB - Publicador Instagram (Sección 02)", version="1.0.0")

IG_USER_ID = os.getenv("IG_USER_ID")
IG_ACCESS_TOKEN = os.getenv("IG_ACCESS_TOKEN")
GRAPH_VERSION = os.getenv("GRAPH_API_VERSION", "v21.0")
DB_PATH = "publicaciones_agpub.db"


# --- 1. BASE DE DATOS DE TRAZABILIDAD E IDEMPOTENCIA (SQLite) ---
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS publicaciones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            execution_id TEXT UNIQUE,
            business_profile_id TEXT,
            approval_id TEXT,
            content_hash TEXT,
            asset_url TEXT,
            caption TEXT,
            modo TEXT,
            estado TEXT,
            instagram_media_id TEXT,
            permalink TEXT,
            timestamp TEXT
        )
    """)
    conn.commit()
    conn.close()


init_db()


def get_existing_publication(execution_id: str) -> Optional[Dict[str, Any]]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM publicaciones WHERE execution_id = ?", (execution_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def save_publication(data: Dict[str, Any]):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        INSERT OR REPLACE INTO publicaciones (
            execution_id, business_profile_id, approval_id, content_hash,
            asset_url, caption, modo, estado, instagram_media_id, permalink, timestamp
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        data["execution_id"], data["business_profile_id"], data["approval_id"],
        data["content_hash"], data["asset_url"], data["caption"], data["modo"],
        data["estado"], data["instagram_media_id"], data["permalink"], data["timestamp"]
    ))
    conn.commit()
    conn.close()


# --- 2. MODELO DE ENTRADA OFICIAL DE AG-ORQ ---
class InvokeRequest(BaseModel):
    execution_id: str
    business_profile_id: str
    iteration: Optional[int] = 1
    parsed_request: Optional[Dict[str, Any]] = {}
    contexto_previo: Optional[Dict[str, Any]] = {}
    correction_payload: Optional[Dict[str, Any]] = None
    # Soporte opcional por si se invoca directo en pruebas manuales
    input: Optional[Dict[str, Any]] = None


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


def ok_response(post_id: str, permalink: str, modo: str = "real"):
    return {
        "status": "ok",
        "published": True,
        "platform": "instagram",
        "post_id": post_id,
        "permalink": permalink,
        "modo": modo
    }


def error_response(message: str):
    return {
        "status": "error",
        "message": message
    }


def extract_fields(req: InvokeRequest) -> Dict[str, Any]:
    """Extrae los insumos desde contexto_previo (AG-ORQ) o desde input (pruebas directas)."""
    ctx = req.contexto_previo or {}
    direct = req.input or {}

    # 1. Datos de Auditoría (AG-AUD - Paso 6)
    aud = ctx.get("AG-AUD", {})
    veredicto = aud.get("veredicto", "APROBADO" if direct.get("approval_id") else "")
    approval_id = direct.get("approval_id") or aud.get("approval_id")
    content_hash = direct.get("content_hash") or aud.get("content_hash")

    # 2. Datos de Copywriting (AG-COP - Paso 5)
    cop = ctx.get("AG-COP", {})
    cop_data = cop.get("data", cop)
    raw_caption = direct.get("caption") or cop_data.get("caption") or ""
    hashtags = cop_data.get("hashtags", [])
    cta = cop_data.get("cta", "")

    # Unir caption + CTA + hashtags si vienen separados
    caption_parts = [raw_caption.strip()] if raw_caption else []
    if cta and cta.strip() and cta.strip() not in raw_caption:
        caption_parts.append(cta.strip())
    if isinstance(hashtags, list) and hashtags:
        tags_str = " ".join(t if t.startswith("#") else f"#{t}" for t in hashtags)
        if tags_str not in raw_caption:
            caption_parts.append(tags_str)
    full_caption = "\n\n".join(caption_parts)

    # 3. Datos Visuales / Borrador (AG-BOR - Paso 4 o AG-VIS)
    bor = ctx.get("AG-BOR", ctx.get("AG-VIS", {}))
    bor_data = bor.get("data", bor)
    asset_url = (
        direct.get("asset_url")
        or bor_data.get("asset_url")
        or bor_data.get("image_url")
        or bor_data.get("url_imagen")
        or ""
    )
    alt_text = direct.get("alt_text") or bor_data.get("alt_text") or ""

    # 4. Modo de ejecución ("real" por defecto cuando viene del Orquestador, o "dry_run" si se especifica)
    parsed = req.parsed_request or {}
    modo = direct.get("modo") or parsed.get("modo") or os.getenv("DEFAULT_MODE", "real")

    return {
        "veredicto": veredicto,
        "approval_id": approval_id,
        "content_hash": content_hash,
        "caption": full_caption,
        "asset_url": asset_url,
        "alt_text": alt_text,
        "modo": modo
    }


# --- 3. ENDPOINTS OBLIGATORIOS ---
@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "agent_id": "AG-PUB",
        "version": "1.0.0",
        "instagram_configured": bool(IG_USER_ID and IG_ACCESS_TOKEN),
        "timestamp": now_iso()
    }


@app.post("/invoke")
def invoke_publisher(req: InvokeRequest):
    # A. Verificar Idempotencia
    existing = get_existing_publication(req.execution_id)
    if existing and existing["estado"] == "published":
        return ok_response(
            post_id=existing["instagram_media_id"],
            permalink=existing["permalink"],
            modo=existing["modo"]
        )

    data = extract_fields(req)

    # B. Control clave: Sin aprobación válida de AG-AUD no se publica
    if data["veredicto"] and data["veredicto"].upper() != "APROBADO":
        return error_response(f"Rechazado: el veredicto de AG-AUD es '{data['veredicto']}', no APROBADO.")

    if not data["approval_id"] or not str(data["approval_id"]).strip():
        return error_response("Rechazado por seguridad: falta approval_id válido de AG-AUD.")

    if not data["content_hash"] or not str(data["content_hash"]).strip():
        return error_response("Rechazado por seguridad: falta content_hash de AG-AUD.")

    # C. Validar texto y límites de Instagram
    if not data["caption"]:
        return error_response("No se encontró caption en contexto_previo['AG-COP'].")

    if len(data["caption"]) > 2200:
        return error_response(f"El caption excede el límite de Instagram ({len(data['caption'])}/2200 caracteres).")

    # D. Verificar URL de imagen HTTPS
    if not data["asset_url"].startswith("https://"):
        return error_response("No se encontró una asset_url válida con protocolo HTTPS en contexto_previo['AG-BOR'].")

    try:
        img_check = requests.head(data["asset_url"], timeout=10, allow_redirects=True)
        if img_check.status_code >= 400:
            return error_response(f"La URL de la imagen devolvió HTTP {img_check.status_code} (inaccesible).")
    except requests.RequestException as e:
        return error_response(f"No se pudo conectar con asset_url: {str(e)}")

    # E. Ejecución en modo DRY_RUN
    if data["modo"] == "dry_run":
        ts = now_iso()
        fake_id = f"DRY_{req.execution_id}"
        fake_link = f"https://www.instagram.com/p/{fake_id}/"
        save_publication({
            "execution_id": req.execution_id,
            "business_profile_id": req.business_profile_id,
            "approval_id": data["approval_id"],
            "content_hash": data["content_hash"],
            "asset_url": data["asset_url"],
            "caption": data["caption"],
            "modo": "dry_run",
            "estado": "published",
            "instagram_media_id": fake_id,
            "permalink": fake_link,
            "timestamp": ts
        })
        return ok_response(post_id=fake_id, permalink=fake_link, modo="dry_run")

    # F. Ejecución en modo REAL (Instagram Graph API)
    if not IG_USER_ID or not IG_ACCESS_TOKEN:
        return error_response("Credenciales de Instagram no configuradas en el servidor.")

    base_url = f"https://graph.facebook.com/{GRAPH_VERSION}/{IG_USER_ID}"

    try:
        container_payload = {
            "image_url": data["asset_url"],
            "caption": data["caption"],
            "access_token": IG_ACCESS_TOKEN
        }
        if data["alt_text"]:
            container_payload["alt_text"] = data["alt_text"]

        r_container = requests.post(f"{base_url}/media", data=container_payload, timeout=20)
        res_container = r_container.json()

        if "id" not in res_container:
            err_msg = res_container.get("error", {}).get("message", "Error creando contenedor en Meta.")
            return error_response(f"Meta API (media): {err_msg}")

        creation_id = res_container["id"]

        # Esperar procesamiento de imagen (máx. 16 segundos para cumplir SLA < 30s)
        for _ in range(8):
            status_res = requests.get(
                f"https://graph.facebook.com/{GRAPH_VERSION}/{creation_id}",
                params={"fields": "status_code", "access_token": IG_ACCESS_TOKEN},
                timeout=10
            ).json()
            status_code = status_res.get("status_code")
            if status_code == "FINISHED":
                break
            if status_code == "ERROR":
                return error_response("Meta API rechazó el procesamiento de la imagen.")
            time.sleep(2)

        # Publicar en el feed
        r_publish = requests.post(
            f"{base_url}/media_publish",
            data={"creation_id": creation_id, "access_token": IG_ACCESS_TOKEN},
            timeout=20
        )
        res_publish = r_publish.json()

        if "id" not in res_publish:
            err_msg = res_publish.get("error", {}).get("message", "Error publicando medio en Meta.")
            return error_response(f"Meta API (media_publish): {err_msg}")

        media_id = res_publish["id"]

        # Obtener permalink
        r_link = requests.get(
            f"https://graph.facebook.com/{GRAPH_VERSION}/{media_id}",
            params={"fields": "permalink", "access_token": IG_ACCESS_TOKEN},
            timeout=15
        )
        permalink = r_link.json().get("permalink", "https://www.instagram.com/contentfactory_sec02/")
        ts = now_iso()

        save_publication({
            "execution_id": req.execution_id,
            "business_profile_id": req.business_profile_id,
            "approval_id": data["approval_id"],
            "content_hash": data["content_hash"],
            "asset_url": data["asset_url"],
            "caption": data["caption"],
            "modo": "real",
            "estado": "published",
            "instagram_media_id": media_id,
            "permalink": permalink,
            "timestamp": ts
        })

        return ok_response(post_id=media_id, permalink=permalink, modo="real")

    except requests.RequestException as e:
        return error_response(f"Falla de red comunicando con Instagram Graph API: {str(e)}")