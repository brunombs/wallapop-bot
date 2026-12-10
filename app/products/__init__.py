"""Product profiles. Importing a module registers it; the import order is the UI's."""

# isort: skip_file
from app.products.base import (  # noqa: F401
    CONDITIONS,
    EXCLUDED_CONDITIONS,
    PAUSA_ENTRE_CAMPOS,
    ProductProfile,
    all_profiles,
    aplicar_efetivos,
    declarou_defeito,
    default_profile_key,
    estado_declarado,
    get_profile,
    perfis_de_codigo,
    register,
    texto_forte,
)
from app.products import generico  # noqa: F401,E402
from app.products import iphone  # noqa: F401,E402
from app.products import macbook  # noqa: F401,E402
from app.products import ipad  # noqa: F401,E402
from app.products import watch  # noqa: F401,E402
from app.products import rayban  # noqa: F401,E402
from app.products import veiculo  # noqa: F401,E402
