"""Perfis de produto, ou seja, como o bot analisa cada tipo de item.

Cada perfil (genérico, iPhone, ...) é DADO, não código de pipeline: define o
prompt de extração, o schema de atributos, como montar a chave de variante
(para agrupar comparáveis) e o rótulo humano. O pipeline de IA (extração,
score, notificação) é genérico e não sabe o que é um iPhone.

Adicionar um produto novo = criar um módulo aqui e registrá-lo. Nenhuma
mudança no núcleo. Ver app/products/base.py.

Os módulos dos seis perfis ainda não existem: eles chegam nas tarefas
seguintes e serão importados aqui, que é o que dispara o `register` de cada um.
"""
from app.products.base import (  # noqa: F401
    CONDITIONS,
    EXCLUDED_CONDITIONS,
    ProductProfile,
    all_profiles,
    aplicar_efetivos,
    declarou_defeito,
    default_profile_key,
    estado_declarado,
    get_profile,
    perfis_de_codigo,
    register,
)
