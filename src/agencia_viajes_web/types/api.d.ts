export interface CredencialesCreate {
    correo: string;
    contrasena: string;
}

export interface CredencialesResponse {
    nombre: string;
    paterno: string;
    tipo_usuario: string;
}

export interface FastAPIError {
    detail?: string;
}

/* ---------- Venta de boletos ---------- */
export interface ContextoVenta {
    atiende: string;
}

export interface ContextoCliente {
    nombre_completo: string;
}

export interface ClienteVenta {
    id_usuario: number;
    nombre_completo: string;
}

export interface CiudadVenta {
    id_ciudad: number;
    nombre: string;
}

export interface PaisVenta {
    id_pais: number;
    nombre: string;
}

export interface ViajeVenta {
    id_viaje: number;
    nombre: string;
    fecha_salida: string;
    fecha_llegada: string;
    costo: number;
    transporte: string;
    asientos_libres: number;
}

export interface AsientoVenta {
    id_asiento: number;
    num_asiento: string;
    ocupado: boolean;
}

/* ---------- Paso de pago ---------- */
export interface BancoPago {
    id_banco: number;
    nombre: string;
}

export interface OpcionesPago {
    bancos: BancoPago[];
    formas_pago: string[];
    tipos_tarjeta: string[];
    plazos: number[];
    pago_inicial_minimo: number; // fracción del total, ej. 0.3
}

export interface PasajeroCompra {
    nombre: string;
    paterno: string;
    materno: string | null;
    num_asiento: string;
    id_pais_emision: number;
    tipo_documento: string;
    numero_documento: string;
}

export interface TarjetaCompra {
    titular_nombre: string;
    titular_paterno: string;
    titular_materno: string | null;
    id_banco: number;
    num_cuenta: string;
    tipo_tarjeta: string;
    ultimos4: string;
}

export interface PagoCompra {
    forma_pago: string;
    tarjeta: TarjetaCompra | null;
    en_parcialidades: boolean;
    pago_inicial: number | null;
    num_parcialidades: number | null;
}

export interface ParcialidadCompra {
    num_parcia: number;
    fecha_vencimiento: string;
    total_parcia: number;
    pagada: boolean;
}

export interface CompraResponse {
    id_reserva: number;
    folio: string;
    metodo_pago: string;
    forma_pago: string;
    estado_pago: string;
    total: number;
    pagado: number;
    saldo: number;
    boletos: { id_boleto: number; num_boleto: string; pasajero: string; num_asiento: string }[];
    parcialidades: ParcialidadCompra[];
}
