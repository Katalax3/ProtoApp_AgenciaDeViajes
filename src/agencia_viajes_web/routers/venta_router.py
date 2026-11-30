from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fpdf import FPDF
from pydantic import BaseModel, Field, model_validator
from psycopg import Connection

from agencia_viajes_web.core.conexion import Conexion
from agencia_viajes_web.core.dependencies import require_role
from agencia_viajes_web.repositories.venta_repo import PAGO_INICIAL_MINIMO, PLAZOS, TIPOS_TARJETA, VentaRepo

db_manager = Conexion()
rol_empleado = require_role("Empleado")

router = APIRouter(
    prefix="/empleado/venta",
    tags=["Venta de boletos"],
    dependencies=[Depends(rol_empleado)],
)


class ContextoOut(BaseModel):
    atiende: str


class ClienteOut(BaseModel):
    id_usuario: int
    nombre_completo: str


class PaisOut(BaseModel):
    id_pais: int
    nombre: str


class ViajeVentaOut(BaseModel):
    id_viaje: int
    nombre: str
    fecha_salida: datetime
    fecha_llegada: datetime
    costo: float
    transporte: str
    asientos_libres: int


class AsientoOut(BaseModel):
    id_asiento: int
    num_asiento: str
    ocupado: bool


class PasajeroIn(BaseModel):
    nombre: str = Field(..., min_length=1, max_length=30)
    paterno: str = Field(..., min_length=1, max_length=30)
    materno: str | None = Field(None, max_length=30)
    num_asiento: str = Field(..., min_length=1, max_length=3)


class BoletosPdfIn(BaseModel):
    id_viaje: int = Field(..., gt=0)
    id_cliente: int = Field(..., gt=0)
    pasajeros: list[PasajeroIn] = Field(..., min_length=1, max_length=10)


# ---------- Paso de pago (lo comparten empleado y cliente) ----------
class BancoOut(BaseModel):
    id_banco: int
    nombre: str


class OpcionesPagoOut(BaseModel):
    bancos: list[BancoOut]
    formas_pago: list[str]
    tipos_tarjeta: list[str]
    plazos: list[int]
    pago_inicial_minimo: float  # fracción del total, ej. 0.3


class PasajeroCompraIn(PasajeroIn):
    id_pais_emision: int = Field(..., gt=0)
    tipo_documento: Literal["INE", "Pasaporte", "Licencia"]
    numero_documento: str = Field(..., min_length=1, max_length=18)


class TarjetaIn(BaseModel):
    titular_nombre: str = Field(..., min_length=1, max_length=30)
    titular_paterno: str = Field(..., min_length=1, max_length=30)
    titular_materno: str | None = Field(None, max_length=30)
    id_banco: int = Field(..., gt=0)
    num_cuenta: str = Field(..., pattern=r"^\d{10,18}$")
    tipo_tarjeta: Literal["Crédito", "Débito"]
    ultimos4: str = Field(..., pattern=r"^\d{4}$")


class PagoIn(BaseModel):
    forma_pago: Literal["Efectivo", "Tarjeta"]
    tarjeta: TarjetaIn | None = None
    en_parcialidades: bool = False
    pago_inicial: Decimal | None = Field(None, gt=0, max_digits=8, decimal_places=2)
    num_parcialidades: int | None = None

    @model_validator(mode="after")
    def revisar(self):
        if self.forma_pago == "Tarjeta" and self.tarjeta is None:
            raise ValueError("Con tarjeta hay que indicar titular, banco, cuenta y tarjeta.")
        if self.forma_pago == "Efectivo":
            self.tarjeta = None
        if self.en_parcialidades and (self.pago_inicial is None or self.num_parcialidades is None):
            raise ValueError("Indica el pago inicial y el número de parcialidades.")
        return self


class CompraIn(BaseModel):
    id_viaje: int = Field(..., gt=0)
    pasajeros: list[PasajeroCompraIn] = Field(..., min_length=1, max_length=10)
    pago: PagoIn


class VentaIn(CompraIn):
    id_cliente: int = Field(..., gt=0)


class BoletoCompraOut(BaseModel):
    id_boleto: int
    num_boleto: str
    pasajero: str
    num_asiento: str


class ParcialidadOut(BaseModel):
    num_parcia: int
    fecha_vencimiento: date
    total_parcia: float
    pagada: bool


class CompraOut(BaseModel):
    id_reserva: int
    folio: str
    metodo_pago: str
    forma_pago: str
    estado_pago: str
    total: float
    pagado: float
    saldo: float
    boletos: list[BoletoCompraOut]
    parcialidades: list[ParcialidadOut]


def opciones_pago(db: Connection) -> dict:
    datos = VentaRepo(db).obtener_opciones_pago()
    return {
        **datos,
        "tipos_tarjeta": list(TIPOS_TARJETA),
        "plazos": list(PLAZOS),
        "pago_inicial_minimo": float(PAGO_INICIAL_MINIMO),
    }


def limpiar_pasajeros(pasajeros: list[PasajeroIn]) -> list[dict]:
    """Quita espacios y valida que cada pasajero traiga nombre y apellido paterno."""
    limpios = []
    for i, p in enumerate(pasajeros, start=1):
        datos = p.model_dump()
        nombre, paterno = p.nombre.strip(), p.paterno.strip()
        if not nombre or not paterno:
            raise HTTPException(status_code=400, detail=f"Escribe el nombre y apellido paterno del pasajero {i}.")
        datos.update(nombre=nombre, paterno=paterno,
                     materno=(p.materno or "").strip() or None, num_asiento=p.num_asiento.strip())
        if "numero_documento" in datos:
            datos["numero_documento"] = datos["numero_documento"].strip().upper()
            if not datos["numero_documento"]:
                raise HTTPException(status_code=400, detail=f"Escribe el número de documento del pasajero {i}.")
        limpios.append(datos)
    return limpios


def registrar_compra(db: Connection, payload: CompraIn, id_cliente: int, id_agencia: int | None) -> dict:
    pago = payload.pago.model_dump()
    if pago["tarjeta"]:
        t = pago["tarjeta"]
        t["titular_nombre"], t["titular_paterno"] = t["titular_nombre"].strip(), t["titular_paterno"].strip()
        t["titular_materno"] = (t["titular_materno"] or "").strip() or None
        if not t["titular_nombre"] or not t["titular_paterno"]:
            raise HTTPException(status_code=400, detail="Escribe el nombre y apellido paterno del titular.")
    try:
        return VentaRepo(db).registrar_compra(
            payload.id_viaje, id_cliente, id_agencia, limpiar_pasajeros(payload.pasajeros), pago)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def pdf_reserva(db: Connection, id_reserva: int, id_cliente: int | None = None) -> Response:
    boletos = VentaRepo(db).obtener_boletos_reserva(id_reserva, id_cliente)
    if not boletos:
        raise HTTPException(status_code=404, detail="Reserva no encontrada")
    return _pdf_boletos(boletos[0], [{"pasajero": b["pasajero"], "num_asiento": b["num_asiento"]} for b in boletos])


@router.get("/api/contexto", response_model=ContextoOut)
def contexto(usuario: dict = Depends(rol_empleado)):
    return {"atiende": f"{usuario['nombre']} {usuario['paterno']}"}


@router.get("/api/clientes", response_model=list[ClienteOut])
def buscar_clientes(q: str = Query("", max_length=60), db: Connection = Depends(db_manager.get_db)):
    return VentaRepo(db).buscar_clientes(q)


@router.get("/api/paises", response_model=list[PaisOut])
def listar_paises(db: Connection = Depends(db_manager.get_db)):
    return VentaRepo(db).obtener_paises()


@router.get("/api/viajes", response_model=list[ViajeVentaOut])
def listar_viajes(
    id_ciudad_origen: int = Query(..., gt=0),
    id_ciudad_destino: int = Query(..., gt=0),
    fecha: date = Query(...),
    db: Connection = Depends(db_manager.get_db),
):
    if id_ciudad_origen == id_ciudad_destino:
        raise HTTPException(status_code=400, detail="El origen y el destino deben ser distintos.")
    if fecha < date.today():
        raise HTTPException(status_code=400, detail="La fecha no puede ser menor a la actual.")
    return VentaRepo(db).buscar_viajes(id_ciudad_origen, id_ciudad_destino, fecha)


@router.get("/api/viajes/{id_viaje}/asientos", response_model=list[AsientoOut])
def listar_asientos(id_viaje: int, db: Connection = Depends(db_manager.get_db)):
    return VentaRepo(db).obtener_asientos(id_viaje)


@router.get("/api/pago/opciones", response_model=OpcionesPagoOut)
def listar_opciones_pago(db: Connection = Depends(db_manager.get_db)):
    return opciones_pago(db)


@router.post("/api/compras", response_model=CompraOut, status_code=201)
def vender_boletos(
    payload: VentaIn,
    usuario: dict = Depends(rol_empleado),
    db: Connection = Depends(db_manager.get_db),
):
    if not usuario.get("id_agencia"):
        raise HTTPException(status_code=400, detail="Tu usuario no tiene una agencia asignada.")
    return registrar_compra(db, payload, payload.id_cliente, usuario["id_agencia"])


@router.get("/api/reservas/{id_reserva}/pdf")
def descargar_pdf_reserva(id_reserva: int, db: Connection = Depends(db_manager.get_db)):
    return pdf_reserva(db, id_reserva)


MESES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def _pdf_boletos(base: dict, boletos: list[dict]) -> Response:
    """PDF 'Boleto de Autobús', una página por pasajero.
    base trae: cliente, fecha_salida, origen, destino, transporte.
    Cada boleto trae: pasajero, num_asiento."""

    # Las fuentes base de fpdf2 solo soportan latin-1
    def t(valor) -> str:
        return str(valor).encode("latin-1", "replace").decode("latin-1")

    f = base["fecha_salida"]
    fecha_salida = f"{f.day:02d}/{MESES[f.month - 1]}/{f.year}"
    hora_salida = f.strftime("%H:%M")

    pdf = FPDF()
    pdf.set_margins(20, 20, 20)

    def fila(etiqueta: str, valor: str, espacio: float = 0):
        pdf.set_font("Helvetica", style="B", size=13)
        ancho = pdf.get_string_width(etiqueta + " ") + 1
        pdf.cell(ancho, 9, etiqueta, new_x="RIGHT", new_y="TOP")
        pdf.set_font("Helvetica", size=13)
        pdf.cell(0, 9, t(valor), new_x="LMARGIN", new_y="NEXT")
        if espacio:
            pdf.ln(espacio)

    for bol in boletos:
        pdf.add_page()
        pdf.set_y(25)
        pdf.set_font("Helvetica", style="B", size=20)
        pdf.set_text_color(0, 0, 0)
        pdf.cell(0, 12, "BOLETO DE AUTOBÚS", new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(0, 0, 0)
        pdf.line(20, pdf.get_y() + 1, 190, pdf.get_y() + 1)
        pdf.ln(10)

        fila("Cliente:", base["cliente"])
        fila("Pasajero:", bol["pasajero"], espacio=4)
        fila("Fecha de salida:", fecha_salida)
        fila("Hora de salida:", hora_salida, espacio=4)
        fila("Origen:", base["origen"])
        fila("Destino:", base["destino"], espacio=4)
        fila("Asiento:", bol["num_asiento"])
        fila("Autobús:", base["transporte"])

    nombre = "boleto_de_autobus.pdf" if len(boletos) == 1 else "boletos_de_autobus.pdf"
    return Response(
        content=bytes(pdf.output()),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={nombre}"},
    )


# Boletos con lo elegido en pantalla (todavía no se registra la venta)
@router.post("/api/boleto-pdf")
def pdf_boletos_en_pantalla(payload: BoletosPdfIn, db: Connection = Depends(db_manager.get_db)):
    pasajeros = []
    for i, p in enumerate(payload.pasajeros, start=1):
        nombre, paterno = p.nombre.strip(), p.paterno.strip()
        if not nombre or not paterno:
            raise HTTPException(status_code=400, detail=f"Escribe el nombre y apellido paterno del pasajero {i}.")
        pasajeros.append({
            "nombre": nombre,
            "paterno": paterno,
            "materno": (p.materno or "").strip() or None,
            "num_asiento": p.num_asiento.strip(),
        })
    try:
        base, boletos = VentaRepo(db).preparar_boletos(payload.id_viaje, payload.id_cliente, pasajeros)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _pdf_boletos(base, boletos)


# Boleto ya registrado en la BD (se usará cuando exista el paso de pago)
@router.get("/api/boletos/{id_boleto}/pdf")
def descargar_pdf_boleto(id_boleto: int, db: Connection = Depends(db_manager.get_db)):
    b = VentaRepo(db).obtener_boleto(id_boleto)
    if not b:
        raise HTTPException(status_code=404, detail="Boleto no encontrado")
    return _pdf_boletos(b, [{"pasajero": b["pasajero"], "num_asiento": b["num_asiento"]}])
