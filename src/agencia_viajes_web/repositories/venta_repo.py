import calendar
import secrets
from datetime import date
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from typing import Any

from psycopg import errors, sql
from agencia_viajes_web import BaseRepo

# ---------- Reglas del pago en parcialidades ----------
PAGO_INICIAL_MINIMO = Decimal("0.30")  # hoy se paga al menos el 30 % del total
PLAZOS = (2, 3, 6, 9, 12)              # parcialidades mensuales que se pueden elegir para el resto
TIPOS_TARJETA = ("Crédito", "Débito")
CENTAVO = Decimal("0.01")


def pago_minimo(total: Decimal) -> Decimal:
    return (total * PAGO_INICIAL_MINIMO).quantize(CENTAVO, rounding=ROUND_UP)


def sumar_meses(fecha: date, meses: int) -> date:
    m = fecha.month - 1 + meses
    anio, mes = fecha.year + m // 12, m % 12 + 1
    return date(anio, mes, min(fecha.day, calendar.monthrange(anio, mes)[1]))


def plan_parcialidades(total: Decimal, pago_inicial: Decimal | None, num: int | None) -> list[dict[str, Any]]:
    """Parcialidad 1 = pago inicial (vence hoy). El resto se divide en `num` pagos mensuales;
    el último absorbe los centavos que sobren del redondeo."""
    if pago_inicial is None or num is None:
        raise ValueError("Indica el pago inicial y el número de parcialidades.")
    pago_inicial = pago_inicial.quantize(CENTAVO)
    minimo = pago_minimo(total)
    if pago_inicial < minimo:
        raise ValueError(f"El pago inicial mínimo es ${minimo:,.2f} ({PAGO_INICIAL_MINIMO:.0%} del total).")
    if pago_inicial >= total:
        raise ValueError("Si pagas el total hoy, elige pago en una sola exhibición.")
    if num not in PLAZOS:
        raise ValueError("Número de parcialidades no válido.")
    resto = total - pago_inicial
    cuota = (resto / num).quantize(CENTAVO, rounding=ROUND_DOWN)
    if cuota <= 0:
        raise ValueError(f"El saldo es muy pequeño para dividirlo en {num} parcialidades.")
    hoy = date.today()
    plan = [{"num_parcia": 1, "fecha_vencimiento": hoy, "total_parcia": pago_inicial}]
    for k in range(1, num + 1):
        monto = cuota if k < num else resto - cuota * (num - 1)
        plan.append({"num_parcia": k + 1, "fecha_vencimiento": sumar_meses(hoy, k), "total_parcia": monto})
    return plan


class VentaRepo(BaseRepo):
    def __init__(self, conn, tabla: str = "boleto") -> None:
        super().__init__(conn, tabla)

    # ---------- Catálogos para los combos ----------
    def buscar_clientes(self, texto: str, limite: int = 10) -> list[dict[str, Any]]:
        """Busca clientes por nombre, paterno o materno. Cada palabra escrita debe aparecer en el nombre completo."""
        terminos = [t for t in texto.split() if t]
        if not terminos:
            return []
        condiciones = " AND ".join(
            ["(nombre || ' ' || paterno || ' ' || COALESCE(materno, '')) ILIKE %s"] * len(terminos)
        )
        params: list[Any] = [
            "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for t in terminos
        ]
        params.append(limite)
        try:
            with self.conn.cursor() as cur:
                cur.execute(f"""
                    SELECT id_usuario,
                           TRIM(nombre || ' ' || paterno || ' ' || COALESCE(materno, '')) AS nombre_completo
                    FROM usuario
                    WHERE tipo_usuario = 'Cliente' AND {condiciones}
                    ORDER BY nombre, paterno, materno
                    LIMIT %s
                """, params)
                return cur.fetchall()
        except errors.Error as e:
            print(f"Error al buscar clientes: {e}")
            self.conn.rollback()
            return []

    def obtener_paises(self) -> list[dict[str, Any]]:
        try:
            with self.conn.cursor() as cur:
                cur.execute("SELECT id_pais, nombre FROM pais ORDER BY nombre")
                return cur.fetchall()
        except errors.Error as e:
            print(f"Error al obtener países: {e}")
            self.conn.rollback()
            return []

    # ---------- Lista de viajes por ruta y fecha ----------
    def buscar_viajes(self, id_origen: int, id_destino: int, fecha: date) -> list[dict[str, Any]]:
        try:
            with self.conn.cursor() as cur:
                cur.execute("""
                    SELECT v.id_viaje,
                           nv.nombre,
                           v.fecha_salida,
                           v.fecha_llegada,
                           v.costo,
                           t.nombre AS transporte,
                           (SELECT COUNT(*) FROM asiento a WHERE a.id_transporte = v.id_transporte)
                         - (SELECT COUNT(*) FROM detalles_reserva d WHERE d.id_viaje = v.id_viaje)
                           AS asientos_libres
                    FROM viaje v
                    JOIN nombre_viaje nv ON nv.id_nombre_viaje = v.id_nombre_viaje
                    JOIN medio_transporte t ON t.id_transporte = v.id_transporte
                    WHERE v.id_ciudad_origen = %s
                      AND v.id_ciudad_destino = %s
                      AND v.fecha_salida::date = %s
                    ORDER BY v.fecha_salida
                """, (id_origen, id_destino, fecha))
                return cur.fetchall()
        except errors.Error as e:
            print(f"Error al buscar viajes: {e}")
            self.conn.rollback()
            return []

    def obtener_asientos(self, id_viaje: int) -> list[dict[str, Any]]:
        try:
            with self.conn.cursor() as cur:
                cur.execute("""
                    SELECT a.id_asiento,
                           a.num_asiento,
                           (d.id_detalles_reserva IS NOT NULL) AS ocupado
                    FROM viaje v
                    JOIN asiento a ON a.id_transporte = v.id_transporte
                    LEFT JOIN detalles_reserva d
                           ON d.id_asiento = a.id_asiento AND d.id_viaje = v.id_viaje
                    WHERE v.id_viaje = %s
                    ORDER BY LENGTH(a.num_asiento), a.num_asiento
                """, (id_viaje,))
                return cur.fetchall()
        except errors.Error as e:
            print(f"Error al obtener asientos: {e}")
            self.conn.rollback()
            return []

    # ---------- Opciones del paso de pago ----------
    def obtener_opciones_pago(self) -> dict[str, Any]:
        try:
            with self.conn.cursor() as cur:
                cur.execute("SELECT id_banco, nombre FROM banco ORDER BY nombre")
                bancos = cur.fetchall()
                cur.execute("SELECT nombre FROM forma_pago ORDER BY nombre")
                formas = [f["nombre"] for f in cur.fetchall()]
            return {"bancos": bancos, "formas_pago": formas}
        except errors.Error as e:
            print(f"Error al obtener las opciones de pago: {e}")
            self.conn.rollback()
            return {"bancos": [], "formas_pago": []}

    # ---------- Compra con su pago (todo en una sola transacción) ----------
    def registrar_compra(self, id_viaje: int, id_cliente: int, id_agencia: int | None,
                         pasajeros: list[dict[str, Any]], pago: dict[str, Any]) -> dict[str, Any]:
        """Registra reserva, pasajeros, boletos, factura, parcialidades y el pago de hoy.
        id_agencia es la del empleado; si es None (compra en línea) se usa la que ya vende el viaje.
        Lanza ValueError con mensaje legible si algo no cuadra."""
        try:
            with self.conn.cursor() as cur:
                # 1. Viaje y cliente
                cur.execute("SELECT id_transporte, costo, fecha_salida FROM viaje WHERE id_viaje = %s", (id_viaje,))
                viaje = cur.fetchone()
                if not viaje:
                    raise ValueError("El viaje no existe.")
                if viaje["fecha_salida"].date() < date.today():
                    raise ValueError("No se pueden vender boletos de viajes que ya salieron.")
                cur.execute("SELECT 1 FROM usuario WHERE id_usuario = %s AND tipo_usuario = 'Cliente'", (id_cliente,))
                if not cur.fetchone():
                    raise ValueError("El cliente no existe.")

                # 2. Total y plan de pagos (se valida antes de escribir nada)
                total: Decimal = viaje["costo"] * len(pasajeros)
                plan = (plan_parcialidades(total, pago["pago_inicial"], pago["num_parcialidades"])
                        if pago["en_parcialidades"] else [])
                pagado_hoy = plan[0]["total_parcia"] if plan else total

                # 3. Agencia: la del empleado; en línea, la que ya vende el viaje (o la primera registrada)
                if id_agencia is None:
                    cur.execute("""
                        SELECT COALESCE(
                            (SELECT MIN(id_agencia) FROM agencia_viaje WHERE id_viaje = %s),
                            (SELECT MIN(id_agencia) FROM agencia)
                        ) AS id_agencia
                    """, (id_viaje,))
                    id_agencia = cur.fetchone()["id_agencia"]
                    if id_agencia is None:
                        raise ValueError("No hay agencias registradas para vender este viaje.")
                cur.execute(
                    "INSERT INTO agencia_viaje (id_agencia, id_viaje) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (id_agencia, id_viaje),
                )

                # 4. Reserva
                estado = "Parcial" if plan else "Liquidado"
                cur.execute(
                    """INSERT INTO reserva (id_viaje, id_agencia, id_cliente, fecha_reserva, id_estado_pago)
                       VALUES (%s, %s, %s, NOW(), %s) RETURNING id_reserva""",
                    (id_viaje, id_agencia, id_cliente, self._id_catalogo(cur, "estado_pago", estado)),
                )
                id_reserva = cur.fetchone()["id_reserva"]

                # 5. Un detalle y un boleto por pasajero
                boletos: list[dict[str, Any]] = []
                usados: set[str] = set()
                for p in pasajeros:
                    num = p["num_asiento"]
                    if num in usados:
                        raise ValueError(f"El asiento {num} está repetido entre los pasajeros.")
                    usados.add(num)

                    cur.execute(
                        "SELECT id_asiento FROM asiento WHERE id_transporte = %s AND num_asiento = %s",
                        (viaje["id_transporte"], num),
                    )
                    asiento = cur.fetchone()
                    if not asiento:
                        raise ValueError(f"El asiento {num} no existe en este autobús.")
                    cur.execute(
                        "SELECT 1 FROM detalles_reserva WHERE id_viaje = %s AND id_asiento = %s",
                        (id_viaje, asiento["id_asiento"]),
                    )
                    if cur.fetchone():
                        raise ValueError(f"El asiento {num} ya está ocupado.")

                    # Pasajero + documento de identidad (se reutilizan si el documento ya existe)
                    cur.execute(
                        """SELECT id_documento_identidad, id_pasajero FROM documento_identidad
                           WHERE numero_documento = %s AND tipo_documento = %s AND id_pais_emision = %s""",
                        (p["numero_documento"], p["tipo_documento"], p["id_pais_emision"]),
                    )
                    doc = cur.fetchone()
                    if doc:
                        id_pasajero, id_doc = doc["id_pasajero"], doc["id_documento_identidad"]
                    else:
                        cur.execute(
                            "INSERT INTO pasajero (nombre, paterno, materno) VALUES (%s, %s, %s) RETURNING id_pasajero",
                            (p["nombre"], p["paterno"], p["materno"]),
                        )
                        id_pasajero = cur.fetchone()["id_pasajero"]
                        cur.execute(
                            """INSERT INTO documento_identidad (id_pasajero, id_pais_emision, tipo_documento, numero_documento)
                               VALUES (%s, %s, %s, %s) RETURNING id_documento_identidad""",
                            (id_pasajero, p["id_pais_emision"], p["tipo_documento"], p["numero_documento"]),
                        )
                        id_doc = cur.fetchone()["id_documento_identidad"]

                    cur.execute(
                        "SELECT 1 FROM detalles_reserva WHERE id_pasajero = %s AND id_viaje = %s",
                        (id_pasajero, id_viaje),
                    )
                    if cur.fetchone():
                        raise ValueError(f"El documento {p['numero_documento']} ya tiene un boleto para este viaje.")

                    cur.execute(
                        """INSERT INTO detalles_reserva (id_reserva, id_viaje, id_pasajero, id_documento_identidad, id_asiento)
                           VALUES (%s, %s, %s, %s, %s) RETURNING id_detalles_reserva""",
                        (id_reserva, id_viaje, id_pasajero, id_doc, asiento["id_asiento"]),
                    )
                    id_detalles = cur.fetchone()["id_detalles_reserva"]

                    num_boleto = secrets.token_hex(8).upper()  # 16 caracteres
                    cur.execute(
                        """INSERT INTO boleto (id_detalles_reserva, num_boleto, fecha_emision, precio)
                           VALUES (%s, %s, NOW(), %s) RETURNING id_boleto""",
                        (id_detalles, num_boleto, viaje["costo"]),
                    )
                    nombre = " ".join(x for x in (p["nombre"], p["paterno"], p["materno"]) if x)
                    boletos.append({"id_boleto": cur.fetchone()["id_boleto"], "num_boleto": num_boleto,
                                    "pasajero": nombre, "num_asiento": num})

                # 6. Factura: PUE = una sola exhibición, PPD = en parcialidades
                folio = secrets.randbits(100)  # cabe en NUMERIC(36)
                metodo = "PPD" if plan else "PUE"
                cur.execute(
                    """INSERT INTO factura (id_reserva, id_viaje, folio, fecha_emision, total_factura, metodo_pago)
                       VALUES (%s, %s, %s, NOW(), %s, %s) RETURNING id_factura""",
                    (id_reserva, id_viaje, folio, total, metodo),
                )
                id_factura = cur.fetchone()["id_factura"]

                # 7. Forma de pago (con tarjeta se guarda titular, cuenta y solo los últimos 4 dígitos)
                id_forma = self._id_catalogo(cur, "forma_pago", pago["forma_pago"])
                id_tarjeta = None
                if pago["forma_pago"] == "Tarjeta":
                    if not pago.get("tarjeta"):
                        raise ValueError("Faltan los datos de la tarjeta.")
                    id_tarjeta = self._registrar_tarjeta(cur, pago["tarjeta"])

                # 8. Parcialidades y el pago de hoy
                if plan:
                    id_primera = None
                    for item in plan:
                        cur.execute(
                            """INSERT INTO parcialidad (id_factura, num_parcia, fecha_vencimiento, total_parcia)
                               VALUES (%s, %s, %s, %s) RETURNING id_parcialidad""",
                            (id_factura, item["num_parcia"], item["fecha_vencimiento"], item["total_parcia"]),
                        )
                        id_parcia = cur.fetchone()["id_parcialidad"]
                        if id_primera is None:
                            id_primera = id_parcia
                    cur.execute(
                        """INSERT INTO pago (id_parcialidad, id_forma_pago, id_tarjeta, monto_pago, fecha_pago)
                           VALUES (%s, %s, %s, %s, NOW())""",
                        (id_primera, id_forma, id_tarjeta, pagado_hoy),
                    )
                else:
                    cur.execute(
                        """INSERT INTO pago (id_factura, id_forma_pago, id_tarjeta, monto_pago, fecha_pago)
                           VALUES (%s, %s, %s, %s, NOW())""",
                        (id_factura, id_forma, id_tarjeta, total),
                    )

            self.conn.commit()
            return {
                "id_reserva": id_reserva,
                "folio": str(folio),
                "metodo_pago": metodo,
                "forma_pago": pago["forma_pago"],
                "estado_pago": estado,
                "total": total,
                "pagado": pagado_hoy,
                "saldo": total - pagado_hoy,
                "boletos": boletos,
                "parcialidades": [{**item, "pagada": i == 0} for i, item in enumerate(plan)],
            }

        except ValueError:
            self.conn.rollback()
            raise
        except errors.UniqueViolation:
            # Alguien más tomó el asiento justo en medio de la operación
            self.conn.rollback()
            raise ValueError("Un asiento o pasajero ya tiene boleto en este viaje. Revisa y vuelve a intentarlo.")
        except errors.Error as e:
            print(f"Error al registrar la compra: {e}")
            self.conn.rollback()
            raise

    @staticmethod
    def _id_catalogo(cur, tabla: str, nombre: str) -> int:
        id_col = f"id_{tabla}"
        cur.execute(
            sql.SQL("SELECT {id} FROM {tabla} WHERE nombre = %s").format(
                id=sql.Identifier(id_col), tabla=sql.Identifier(tabla)),
            (nombre,),
        )
        fila = cur.fetchone()
        if not fila:
            raise ValueError(f"Falta '{nombre}' en el catálogo {tabla}.")
        return fila[id_col]

    @staticmethod
    def _registrar_tarjeta(cur, t: dict[str, Any]) -> int:
        cur.execute("SELECT 1 FROM banco WHERE id_banco = %s", (t["id_banco"],))
        if not cur.fetchone():
            raise ValueError("El banco no existe.")

        # Se reutiliza la cuenta si ya está registrada con el mismo titular
        cur.execute("""
            SELECT c.id_cuenta FROM cuenta c
            JOIN titular ti ON ti.id_titular = c.id_titular
            WHERE c.id_banco = %s AND c.num_cuenta = %s
              AND ti.nombre = %s AND ti.paterno = %s AND ti.materno IS NOT DISTINCT FROM %s
        """, (t["id_banco"], t["num_cuenta"], t["titular_nombre"], t["titular_paterno"], t["titular_materno"]))
        cuenta = cur.fetchone()
        if cuenta:
            id_cuenta = cuenta["id_cuenta"]
        else:
            cur.execute(
                "INSERT INTO titular (nombre, paterno, materno) VALUES (%s, %s, %s) RETURNING id_titular",
                (t["titular_nombre"], t["titular_paterno"], t["titular_materno"]),
            )
            id_titular = cur.fetchone()["id_titular"]
            cur.execute(
                "INSERT INTO cuenta (id_titular, id_banco, num_cuenta) VALUES (%s, %s, %s) RETURNING id_cuenta",
                (id_titular, t["id_banco"], t["num_cuenta"]),
            )
            id_cuenta = cur.fetchone()["id_cuenta"]

        cur.execute(
            "SELECT id_tarjeta FROM tarjeta WHERE id_cuenta = %s AND tipo_tarjeta = %s AND ultimos4 = %s",
            (id_cuenta, t["tipo_tarjeta"], t["ultimos4"]),
        )
        tarjeta = cur.fetchone()
        if tarjeta:
            return tarjeta["id_tarjeta"]
        cur.execute(
            "INSERT INTO tarjeta (id_cuenta, tipo_tarjeta, ultimos4) VALUES (%s, %s, %s) RETURNING id_tarjeta",
            (id_cuenta, t["tipo_tarjeta"], t["ultimos4"]),
        )
        return cur.fetchone()["id_tarjeta"]

    # ---------- Boletos "en borrador": se arman con lo elegido en pantalla, sin guardar nada ----------
    def preparar_boletos(self, id_viaje: int, id_cliente: int | None, pasajeros: list[dict[str, Any]],
                         nombre_cliente: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Valida viaje, fecha, cliente y que cada asiento exista, esté libre y no se repita.
        No escribe nada en la BD. Devuelve (datos comunes, un boleto por pasajero).
        Lanza ValueError con mensaje legible si algo no cuadra."""
        try:
            with self.conn.cursor() as cur:
                cur.execute("""
                    SELECT v.id_transporte, v.fecha_salida,
                           t.nombre AS transporte, co.nombre AS origen, cd.nombre AS destino
                    FROM viaje v
                    JOIN medio_transporte t ON t.id_transporte = v.id_transporte
                    JOIN ciudad co ON co.id_ciudad = v.id_ciudad_origen
                    JOIN ciudad cd ON cd.id_ciudad = v.id_ciudad_destino
                    WHERE v.id_viaje = %s
                """, (id_viaje,))
                viaje = cur.fetchone()
                if not viaje:
                    raise ValueError("El viaje no existe.")
                if viaje["fecha_salida"].date() < date.today():
                    raise ValueError("La fecha de salida no puede ser menor a la de hoy.")

                # Empleado: el cliente se busca por id. Cliente logueado: ya viene su nombre de la sesión.
                if nombre_cliente is None:
                    cur.execute("""
                        SELECT TRIM(nombre || ' ' || paterno || ' ' || COALESCE(materno, '')) AS nombre_completo
                        FROM usuario WHERE id_usuario = %s AND tipo_usuario = 'Cliente'
                    """, (id_cliente,))
                    cliente = cur.fetchone()
                    if not cliente:
                        raise ValueError("El cliente no existe.")
                    nombre_cliente = cliente["nombre_completo"]

                boletos: list[dict[str, Any]] = []
                usados: set[str] = set()
                for i, p in enumerate(pasajeros, start=1):
                    num = p["num_asiento"]
                    if num in usados:
                        raise ValueError(f"El asiento {num} está repetido entre los pasajeros.")
                    usados.add(num)

                    cur.execute(
                        "SELECT id_asiento FROM asiento WHERE id_transporte = %s AND num_asiento = %s",
                        (viaje["id_transporte"], num),
                    )
                    asiento = cur.fetchone()
                    if not asiento:
                        raise ValueError(f"El asiento {num} no existe en este autobús.")

                    cur.execute(
                        "SELECT 1 FROM detalles_reserva WHERE id_viaje = %s AND id_asiento = %s",
                        (id_viaje, asiento["id_asiento"]),
                    )
                    if cur.fetchone():
                        raise ValueError(f"El asiento {num} ya está ocupado.")

                    nombre = " ".join(x for x in (p["nombre"], p["paterno"], p.get("materno")) if x)
                    boletos.append({"pasajero": nombre, "num_asiento": num})

            base = {
                "cliente": nombre_cliente,
                "fecha_salida": viaje["fecha_salida"],
                "origen": viaje["origen"],
                "destino": viaje["destino"],
                "transporte": viaje["transporte"],
            }
            return base, boletos
        except ValueError:
            self.conn.rollback()
            raise
        except errors.Error as e:
            print(f"Error al preparar los boletos: {e}")
            self.conn.rollback()
            raise


    # ---------- Datos para el comprobante PDF ----------
    _SQL_BOLETOS = """
        SELECT b.id_boleto, b.num_boleto, b.fecha_emision, b.precio,
               a.num_asiento,
               t.nombre AS transporte,
               nv.nombre AS nombre_viaje, v.fecha_salida, v.fecha_llegada,
               co.nombre AS origen, cd.nombre AS destino,
               TRIM(u.nombre || ' ' || u.paterno || ' ' || COALESCE(u.materno, '')) AS cliente,
               TRIM(p.nombre || ' ' || p.paterno || ' ' || COALESCE(p.materno, '')) AS pasajero
        FROM boleto b
        JOIN detalles_reserva d ON d.id_detalles_reserva = b.id_detalles_reserva
        JOIN reserva r ON r.id_reserva = d.id_reserva
        JOIN usuario u ON u.id_usuario = r.id_cliente
        JOIN pasajero p ON p.id_pasajero = d.id_pasajero
        JOIN asiento a ON a.id_asiento = d.id_asiento
        JOIN viaje v ON v.id_viaje = d.id_viaje
        JOIN nombre_viaje nv ON nv.id_nombre_viaje = v.id_nombre_viaje
        JOIN medio_transporte t ON t.id_transporte = v.id_transporte
        JOIN ciudad co ON co.id_ciudad = v.id_ciudad_origen
        JOIN ciudad cd ON cd.id_ciudad = v.id_ciudad_destino
    """

    def obtener_boleto(self, id_boleto: int) -> dict[str, Any] | None:
        try:
            with self.conn.cursor() as cur:
                cur.execute(self._SQL_BOLETOS + " WHERE b.id_boleto = %s", (id_boleto,))
                return cur.fetchone()
        except errors.Error as e:
            print(f"Error al obtener boleto: {e}")
            self.conn.rollback()
            return None

    def obtener_boletos_reserva(self, id_reserva: int, id_cliente: int | None = None) -> list[dict[str, Any]]:
        """Boletos de una reserva. Con id_cliente solo regresa algo si la reserva es de ese cliente."""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    self._SQL_BOLETOS + """
                    WHERE r.id_reserva = %s AND (%s::int IS NULL OR r.id_cliente = %s)
                    ORDER BY LENGTH(a.num_asiento), a.num_asiento""",
                    (id_reserva, id_cliente, id_cliente),
                )
                return cur.fetchall()
        except errors.Error as e:
            print(f"Error al obtener los boletos de la reserva: {e}")
            self.conn.rollback()
            return []

    def obtener_pago_reserva(self, id_reserva: int) -> dict[str, Any] | None:
        """Factura, primer pago (con tarjeta si aplica) y parcialidades de una reserva, para el PDF."""
        try:
            with self.conn.cursor() as cur:
                cur.execute("""
                    SELECT f.id_factura, f.folio, f.metodo_pago, f.total_factura, ep.nombre AS estado_pago
                    FROM factura f
                    JOIN reserva r ON r.id_reserva = f.id_reserva
                    JOIN estado_pago ep ON ep.id_estado_pago = r.id_estado_pago
                    WHERE f.id_reserva = %s
                """, (id_reserva,))
                factura = cur.fetchone()
                if not factura:
                    return None

                cur.execute("""
                    SELECT pa.num_parcia, pa.fecha_vencimiento, pa.total_parcia,
                           EXISTS (SELECT 1 FROM pago pg WHERE pg.id_parcialidad = pa.id_parcialidad) AS pagada
                    FROM parcialidad pa
                    WHERE pa.id_factura = %s
                    ORDER BY pa.num_parcia
                """, (factura["id_factura"],))
                parcialidades = cur.fetchall()

                cur.execute("""
                    SELECT pg.monto_pago, pg.fecha_pago, fp.nombre AS forma_pago,
                           ta.tipo_tarjeta, ta.ultimos4, ba.nombre AS banco, cu.num_cuenta,
                           TRIM(ti.nombre || ' ' || ti.paterno || ' ' || COALESCE(ti.materno, '')) AS titular
                    FROM pago pg
                    JOIN forma_pago fp ON fp.id_forma_pago = pg.id_forma_pago
                    LEFT JOIN tarjeta ta ON ta.id_tarjeta = pg.id_tarjeta
                    LEFT JOIN cuenta cu ON cu.id_cuenta = ta.id_cuenta
                    LEFT JOIN titular ti ON ti.id_titular = cu.id_titular
                    LEFT JOIN banco ba ON ba.id_banco = cu.id_banco
                    LEFT JOIN parcialidad pa ON pa.id_parcialidad = pg.id_parcialidad
                    WHERE pg.id_factura = %s OR pa.id_factura = %s
                    ORDER BY pg.fecha_pago
                """, (factura["id_factura"], factura["id_factura"]))
                pagos = cur.fetchall()

                pagado = sum((p["monto_pago"] for p in pagos), Decimal("0"))
                return {
                    **factura,
                    "pagado": pagado,
                    "saldo": factura["total_factura"] - pagado,
                    "primer_pago": pagos[0] if pagos else None,
                    "parcialidades": parcialidades,
                }
        except errors.Error as e:
            print(f"Error al obtener el pago de la reserva: {e}")
            self.conn.rollback()
            return None
