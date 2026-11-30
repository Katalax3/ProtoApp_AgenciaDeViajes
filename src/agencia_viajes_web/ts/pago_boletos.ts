// Paso de pago de la compra de boletos. Lo usan el panel de empleado (Vender) y el de cliente (Comprar).
import type {
    CompraResponse, FastAPIError, OpcionesPago, PagoCompra, PasajeroCompra,
} from "../types/api";

export interface ResumenCompra {
    viaje: string;       // ej. "Cdmx-Guadalajara · Autobús 101"
    salida: string;      // ej. "30/11/2026 08:00"
    cliente: string;
    precio: number;      // precio de un boleto
}

export interface DatosCompra {
    id_viaje: number;
    id_cliente?: number; // solo el empleado lo manda; el cliente compra para sí mismo
    pasajeros: PasajeroCompra[];
    resumen: ResumenCompra;
}

interface ConfigPaso {
    base: string;                      // ej. "/cliente/venta/api"
    contenedor: HTMLElement;           // donde se pinta el paso de pago
    ocultar: HTMLElement[];            // lo que se esconde mientras se paga (selección de viaje, botones…)
    mensaje: (txt: string, tipo?: "ok" | "err" | "") => void;
    alTerminar: () => void;            // "Nueva compra": limpia la pantalla de selección
}

export interface PasoPago {
    abrir: (datos: DatosCompra) => Promise<void>;
    cerrar: () => void;
}

// ---------- Utilidades (el dinero se maneja en centavos para no arrastrar errores de redondeo) ----------
const aCentavos = (n: number): number => Math.round(n * 100);
const dinero = (centavos: number): string =>
    "$" + (centavos / 100).toLocaleString("es-MX", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const esc = (v: unknown): string =>
    String(v).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c] as string));
const pad = (n: number) => String(n).padStart(2, "0");
const fechaCorta = (d: Date): string => `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()}`;
const fechaISO = (iso: string): string => {
    const [a, m, d] = iso.split("-").map(Number);
    return fechaCorta(new Date(a, m - 1, d));
};

// Igual que en el servidor: mismo día del mes, o el último día si ese mes es más corto
const sumarMeses = (f: Date, meses: number): Date => {
    const m = f.getMonth() + meses;
    const anio = f.getFullYear() + Math.floor(m / 12), mes = m % 12;
    const ultimo = new Date(anio, mes + 1, 0).getDate();
    return new Date(anio, mes, Math.min(f.getDate(), ultimo));
};

// Plan de pagos: parcialidad 1 = pago inicial (hoy); el resto en `num` pagos mensuales
const calcularPlan = (totalC: number, inicialC: number, num: number) => {
    const resto = totalC - inicialC;
    const cuota = Math.floor(resto / num);
    const hoy = new Date();
    const plan = [{ num: 1, fecha: hoy, monto: inicialC }];
    for (let k = 1; k <= num; k++) {
        plan.push({ num: k + 1, fecha: sumarMeses(hoy, k), monto: k < num ? cuota : resto - cuota * (num - 1) });
    }
    return plan;
};

export function crearPasoPago(cfg: ConfigPaso): PasoPago {
    const { base, contenedor, ocultar, mensaje } = cfg;
    let opciones: OpcionesPago | null = null;
    let datos: DatosCompra | null = null;
    let enviando = false;

    const pedir = async <T>(url: string, init?: RequestInit): Promise<T> => {
        const res = await fetch(url, init);
        if (res.redirected || (res.ok && !(res.headers.get("content-type") || "").includes("json"))) {
            throw new Error("tu sesión venció, vuelve a iniciar sesión");
        }
        if (!res.ok) {
            const err: FastAPIError & { detail?: unknown } = await res.json().catch(() => ({}));
            if (typeof err.detail === "string") throw new Error(err.detail);
            // Errores de validación de FastAPI (422): se muestra el primero de forma legible
            const lista = Array.isArray(err.detail) ? err.detail as { msg?: string }[] : [];
            throw new Error(lista[0]?.msg?.replace(/^Value error, /, "") || `error ${res.status}`);
        }
        return res.json() as Promise<T>;
    };

    const $ = <T extends HTMLElement>(id: string) => contenedor.querySelector<T>(`#${id}`) as T;
    const totalC = (): number => datos ? aCentavos(datos.resumen.precio) * datos.pasajeros.length : 0;
    const minimoC = (): number => opciones ? Math.ceil(totalC() * opciones.pago_inicial_minimo) : 0;

    const mostrarSeleccion = (verSeleccion: boolean): void => {
        ocultar.forEach(el => { el.hidden = !verSeleccion; });
        contenedor.hidden = verSeleccion;
    };

    const cerrar = (): void => {
        datos = null;
        contenedor.innerHTML = "";
        mostrarSeleccion(true);
    };

    // ---------- Formulario de pago ----------
    const pintarFormulario = (): void => {
        if (!datos || !opciones) return;
        const r = datos.resumen;
        const n = datos.pasajeros.length;
        const campo = (id: string, etiqueta: string, control: string, ayuda = "") =>
            `<div class="venta-campo"><label for="pago-${id}">${etiqueta}</label>${control}${ayuda ? `<small id="pago-${id}-ayuda">${ayuda}</small>` : ""}</div>`;
        const texto = (id: string, max: number, extra = "") =>
            `<input id="pago-${id}" type="text" maxlength="${max}" autocomplete="off" ${extra}>`;
        const opcionesDe = (lista: string[]) => lista.map(x => `<option value="${esc(x)}">${esc(x)}</option>`).join("");

        contenedor.innerHTML = `
            <div class="venta-pasajero pago-resumen">
                <h4>Resumen de la compra</h4>
                <dl>
                    <dt>Cliente</dt><dd>${esc(r.cliente)}</dd>
                    <dt>Viaje</dt><dd>${esc(r.viaje)}</dd>
                    <dt>Salida</dt><dd>${esc(r.salida)}</dd>
                    <dt>Boletos</dt><dd>${n} × ${dinero(aCentavos(r.precio))}</dd>
                    <dt>Total</dt><dd class="pago-total">${dinero(totalC())}</dd>
                </dl>
            </div>

            <div class="venta-pasajero">
                <h4>Forma de pago</h4>
                <div class="venta-grid">
                    ${campo("forma", "Forma de pago", `<select id="pago-forma">${opcionesDe(opciones.formas_pago)}</select>`)}
                </div>
                <div id="pago-tarjeta" class="venta-grid pago-tarjeta" hidden>
                    ${campo("tit-nombre", "Nombre del titular", texto("tit-nombre", 30))}
                    ${campo("tit-paterno", "Apellido paterno del titular", texto("tit-paterno", 30))}
                    ${campo("tit-materno", "Apellido materno (opcional)", texto("tit-materno", 30))}
                    ${campo("banco", "Banco", `<select id="pago-banco"><option value="">Selecciona…</option>${
                        opciones.bancos.map(b => `<option value="${b.id_banco}">${esc(b.nombre)}</option>`).join("")}</select>`,
                        opciones.bancos.length ? "" : "No hay bancos registrados (los da de alta el DBA).")}
                    ${campo("cuenta", "Número de cuenta", texto("cuenta", 18, 'inputmode="numeric" placeholder="10 a 18 dígitos"'))}
                    ${campo("tipo-tarjeta", "Tipo de tarjeta", `<select id="pago-tipo-tarjeta">${opcionesDe(opciones.tipos_tarjeta)}</select>`)}
                    ${campo("num-tarjeta", "Número de tarjeta", texto("num-tarjeta", 19, 'inputmode="numeric" placeholder="16 dígitos"'),
                        "Solo se guardan los últimos 4 dígitos.")}
                </div>
            </div>

            <div class="venta-pasajero">
                <h4>Método de pago</h4>
                <div class="venta-grid">
                    ${campo("metodo", "¿Cómo se paga?", `<select id="pago-metodo">
                        <option value="PUE">Una sola exhibición</option>
                        <option value="PPD">En parcialidades</option>
                    </select>`)}
                </div>
                <div id="pago-parcial" hidden>
                    <div class="venta-grid">
                        ${campo("inicial", "Pago inicial (hoy)",
                            `<input id="pago-inicial" type="number" step="0.01" min="${minimoC() / 100}" max="${(totalC() - 1) / 100}">`,
                            `Mínimo ${Math.round(opciones.pago_inicial_minimo * 100)} % del total: ${dinero(minimoC())}`)}
                        ${campo("plazos", "Parcialidades para el resto", `<select id="pago-plazos">${
                            opciones.plazos.map(p => `<option value="${p}">${p} pagos mensuales</option>`).join("")}</select>`)}
                    </div>
                    <table class="pago-tabla">
                        <thead><tr><th>Parcialidad</th><th>Vence</th><th>Monto</th></tr></thead>
                        <tbody id="pago-plan"></tbody>
                    </table>
                </div>
                <p class="pago-hoy">Se cobra hoy: <strong id="pago-hoy"></strong></p>
            </div>

            <div class="venta-botones">
                <button id="pago-confirmar" class="btn-primary" type="button">Confirmar pago</button>
                <button id="pago-regresar" class="btn-secondary" type="button">Regresar</button>
            </div>`;

        $<HTMLInputElement>("pago-inicial").value = (minimoC() / 100).toFixed(2);
        $<HTMLSelectElement>("pago-forma").addEventListener("change", actualizar);
        $<HTMLSelectElement>("pago-metodo").addEventListener("change", actualizar);
        $<HTMLSelectElement>("pago-plazos").addEventListener("change", actualizar);
        $<HTMLInputElement>("pago-inicial").addEventListener("input", actualizar);
        // Número de tarjeta: solo dígitos, en grupos de 4
        $<HTMLInputElement>("pago-num-tarjeta").addEventListener("input", (e) => {
            const el = e.target as HTMLInputElement;
            el.value = el.value.replace(/\D/g, "").slice(0, 16).replace(/(\d{4})(?=\d)/g, "$1 ");
        });
        $<HTMLInputElement>("pago-cuenta").addEventListener("input", (e) => {
            const el = e.target as HTMLInputElement;
            el.value = el.value.replace(/\D/g, "").slice(0, 18);
        });
        $<HTMLButtonElement>("pago-regresar").addEventListener("click", () => { mensaje(""); cerrar(); });
        $<HTMLButtonElement>("pago-confirmar").addEventListener("click", confirmar);
        actualizar();
    };

    const inicialC = (): number => aCentavos(Number($<HTMLInputElement>("pago-inicial").value) || 0);

    // Muestra/oculta los datos de tarjeta y recalcula el plan de parcialidades
    const actualizar = (): void => {
        const esTarjeta = $<HTMLSelectElement>("pago-forma").value === "Tarjeta";
        const enParcialidades = $<HTMLSelectElement>("pago-metodo").value === "PPD";
        $<HTMLElement>("pago-tarjeta").hidden = !esTarjeta;
        $<HTMLElement>("pago-parcial").hidden = !enParcialidades;

        const hoyEl = $<HTMLElement>("pago-hoy");
        const planEl = $<HTMLElement>("pago-plan");
        if (!enParcialidades) {
            hoyEl.textContent = dinero(totalC());
            return;
        }
        const inicial = inicialC();
        const num = Number($<HTMLSelectElement>("pago-plazos").value);
        if (inicial < minimoC() || inicial >= totalC()) {
            planEl.innerHTML = `<tr><td colspan="3" class="pago-aviso">El pago inicial debe ser de ${
                dinero(minimoC())} a ${dinero(totalC() - 1)}.</td></tr>`;
            hoyEl.textContent = "—";
            return;
        }
        planEl.innerHTML = calcularPlan(totalC(), inicial, num).map(p => `
            <tr>
                <td>${p.num === 1 ? "1 (pago inicial)" : p.num}</td>
                <td>${p.num === 1 ? "Hoy" : fechaCorta(p.fecha)}</td>
                <td>${dinero(p.monto)}</td>
            </tr>`).join("");
        hoyEl.textContent = dinero(inicial);
    };

    // ---------- Validación y envío ----------
    const leerPago = (): PagoCompra | string => {
        const forma = $<HTMLSelectElement>("pago-forma").value;
        const enParcialidades = $<HTMLSelectElement>("pago-metodo").value === "PPD";
        const pago: PagoCompra = {
            forma_pago: forma, tarjeta: null, en_parcialidades: enParcialidades,
            pago_inicial: null, num_parcialidades: null,
        };
        if (forma === "Tarjeta") {
            const val = (id: string) => $<HTMLInputElement>(id).value.trim();
            const digitos = val("pago-num-tarjeta").replace(/\D/g, "");
            if (!val("pago-tit-nombre")) return "Escribe el nombre del titular.";
            if (!val("pago-tit-paterno")) return "Escribe el apellido paterno del titular.";
            if (!val("pago-banco")) return "Selecciona el banco.";
            if (!/^\d{10,18}$/.test(val("pago-cuenta"))) return "El número de cuenta debe tener de 10 a 18 dígitos.";
            if (digitos.length !== 16) return "El número de tarjeta debe tener 16 dígitos.";
            pago.tarjeta = {
                titular_nombre: val("pago-tit-nombre"),
                titular_paterno: val("pago-tit-paterno"),
                titular_materno: val("pago-tit-materno") || null,
                id_banco: Number(val("pago-banco")),
                num_cuenta: val("pago-cuenta"),
                tipo_tarjeta: $<HTMLSelectElement>("pago-tipo-tarjeta").value,
                ultimos4: digitos.slice(-4), // el número completo nunca sale del navegador
            };
        }
        if (enParcialidades) {
            const inicial = inicialC();
            if (inicial < minimoC()) return `El pago inicial mínimo es ${dinero(minimoC())}.`;
            if (inicial >= totalC()) return "Si se paga el total hoy, elige \"Una sola exhibición\".";
            pago.pago_inicial = inicial / 100;
            pago.num_parcialidades = Number($<HTMLSelectElement>("pago-plazos").value);
        }
        return pago;
    };

    const confirmar = async (): Promise<void> => {
        if (!datos || enviando) return;
        const pago = leerPago();
        if (typeof pago === "string") return mensaje(pago, "err");

        const btn = $<HTMLButtonElement>("pago-confirmar");
        enviando = true;
        btn.disabled = true;
        mensaje("Registrando el pago…");
        try {
            const compra = await pedir<CompraResponse>(`${base}/compras`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    id_viaje: datos.id_viaje,
                    ...(datos.id_cliente ? { id_cliente: datos.id_cliente } : {}),
                    pasajeros: datos.pasajeros,
                    pago,
                }),
            });
            pintarConfirmacion(compra);
            mensaje(compra.saldo > 0 ? "Compra registrada. Queda saldo pendiente." : "Compra registrada y pagada.", "ok");
        } catch (e) {
            mensaje((e as Error).message || "No se pudo registrar el pago.", "err");
            btn.disabled = false;
        } finally {
            enviando = false;
        }
    };

    // ---------- Comprobante en pantalla ----------
    const pintarConfirmacion = (c: CompraResponse): void => {
        const filasBoletos = c.boletos.map(b =>
            `<tr><td>${esc(b.num_boleto)}</td><td>${esc(b.pasajero)}</td><td>${esc(b.num_asiento)}</td></tr>`).join("");
        const filasPlan = c.parcialidades.map(p => `
            <tr>
                <td>${p.num_parcia}</td>
                <td>${p.num_parcia === 1 ? "Hoy" : fechaISO(p.fecha_vencimiento)}</td>
                <td>${dinero(aCentavos(p.total_parcia))}</td>
                <td>${p.pagada ? "Pagada" : "Pendiente"}</td>
            </tr>`).join("");
        contenedor.innerHTML = `
            <div class="venta-pasajero pago-resumen">
                <h4>Compra registrada</h4>
                <dl>
                    <dt>Folio</dt><dd>${esc(c.folio)}</dd>
                    <dt>Forma de pago</dt><dd>${esc(c.forma_pago)}</dd>
                    <dt>Método</dt><dd>${c.metodo_pago === "PPD" ? "En parcialidades" : "Una sola exhibición"}</dd>
                    <dt>Estado</dt><dd>${esc(c.estado_pago)}</dd>
                    <dt>Total</dt><dd>${dinero(aCentavos(c.total))}</dd>
                    <dt>Pagado hoy</dt><dd class="pago-total">${dinero(aCentavos(c.pagado))}</dd>
                    <dt>Saldo</dt><dd>${dinero(aCentavos(c.saldo))}</dd>
                </dl>
            </div>
            <div class="venta-pasajero">
                <h4>Boletos</h4>
                <table class="pago-tabla">
                    <thead><tr><th>No. de boleto</th><th>Pasajero</th><th>Asiento</th></tr></thead>
                    <tbody>${filasBoletos}</tbody>
                </table>
            </div>
            ${c.parcialidades.length ? `
            <div class="venta-pasajero">
                <h4>Parcialidades</h4>
                <table class="pago-tabla">
                    <thead><tr><th>#</th><th>Vence</th><th>Monto</th><th>Estado</th></tr></thead>
                    <tbody>${filasPlan}</tbody>
                </table>
            </div>` : ""}
            <div class="venta-botones">
                <button id="pago-pdf" class="btn-primary" type="button">Descargar boletos</button>
                <button id="pago-nueva" class="btn-secondary" type="button">Nueva compra</button>
            </div>`;

        $<HTMLButtonElement>("pago-pdf").addEventListener("click", () => {
            // Descarga directa: el servidor manda el PDF como adjunto
            window.location.href = `${base}/reservas/${c.id_reserva}/pdf`;
        });
        $<HTMLButtonElement>("pago-nueva").addEventListener("click", () => {
            mensaje("");
            cerrar();
            cfg.alTerminar();
        });
    };

    const abrir = async (d: DatosCompra): Promise<void> => {
        datos = d;
        if (!opciones) {
            try {
                opciones = await pedir<OpcionesPago>(`${base}/pago/opciones`);
            } catch (e) {
                datos = null;
                return mensaje(`No se pudieron cargar las opciones de pago (${(e as Error).message}).`, "err");
            }
        }
        mensaje("");
        pintarFormulario();
        mostrarSeleccion(false);
        contenedor.scrollIntoView({ behavior: "smooth", block: "start" });
    };

    return { abrir, cerrar };
}
