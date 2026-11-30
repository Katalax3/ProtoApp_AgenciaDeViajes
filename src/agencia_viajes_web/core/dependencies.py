from fastapi import Request

class NoAutenticadoVista(Exception):
  pass

def require_role(rol_permitido: str):
  def verificador(request: Request):
    usuario = request.session.get("usuario")

    # Las sesiones de antes (sin id_usuario) también regresan al login
    if not usuario or usuario.get("tipo_usuario", "") != rol_permitido or "id_usuario" not in usuario:
      raise NoAutenticadoVista()
    return usuario

  return verificador
