"""Perfis de produto, ou seja, como o bot analisa cada tipo de item.

Cada perfil (genérico, iPhone, ...) é DADO, não código de pipeline: define o
prompt de extração, o schema de atributos, como montar a chave de variante
(para agrupar comparáveis) e o rótulo humano. O pipeline de IA (extração,
score, notificação) é genérico e não sabe o que é um iPhone.

Adicionar um produto novo = criar um módulo aqui e registrá-lo. Nenhuma
mudança no núcleo. Ver app/products/base.py.

O import de cada módulo de perfil aqui embaixo é o que dispara o `register`
dele. O genérico é o PADRÃO (`default_profile_key`), então a linha dele não é
opcional: sem ela, `get_profile` de uma chave desconhecida levantaria KeyError
em vez de cair no padrão.

A ORDEM dos imports é a do `<select>` de tipo de produto no formulário de busca
e a dos agrupamentos da aba Modelos, então perfil novo entra no FIM. O
último é o de veículo.
"""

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
from app.products import generico  # noqa: F401,E402  (o import É o registro)
from app.products import iphone  # noqa: F401,E402
from app.products import macbook  # noqa: F401,E402
from app.products import ipad  # noqa: F401,E402
from app.products import watch  # noqa: F401,E402
from app.products import rayban  # noqa: F401,E402
from app.products import veiculo  # noqa: F401,E402
