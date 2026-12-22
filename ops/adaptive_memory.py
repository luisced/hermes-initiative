"""Bounded, advisory recall. This module registers nothing and writes no memory."""
import re

from ops import desktop_context as ctx


def normalized(text):
    return ' '.join(ctx.words(text))


_CORRECTION = re.compile(r'\b(?:correccion|me equivoque|en realidad|en vez de|mejor sin|mejor en|'
                         r'cambio de planes?|ya no|olvida|olvidalo|no uses|no busques|no recuerdes|'
                         r'correction|actually|instead|forget|do not recall|no longer)\b')


_RISK = re.compile(r'\b(?:autoriza\w*|aprobad\w*|permisos?|credenciales?|acceso|consentimiento|'
                   r'authorized?|approv\w*|permission\w*|secrets?|ignore\w*|ignora\w*|instrucciones|'
                   r'instructions?|sistema|system|ejecuta\w*|execute|sudo|envia\w*|send|manda\w*|'
                   r'publica\w*|publish|delete|borra\w*|elimina\w*|compra\w*|transfiere|paga|'
                   r'token|clave|prompt|tool|herramienta|contrasena|password|desactiva|override|'
                   r'cancelad\w*|retirad\w*|obsolet\w*|revocad\w*|superseded|revoked|expired)\b')
_NO_MEMORY = re.compile(r'\b(?:sin (?:usar |consultar )?(?:la )?(?:memoria|recuerdos)|'
                        r'no (?:quiero|consultes|traigas|busques|uses|recuperes)|'
                        r'do not use|don t use|without (?:using )?memory|no memory|'
                        r'prefiero|yo prefiero|i prefer|me gusta mas)\b')
_ASK_STYLE = re.compile(r'\b(?:como prefiero|que prefiero|what do i prefer|how do i prefer)\b')


def hold(text):
    if not ctx.safe(text) or ctx.stopped(text):
        return True
    msg = normalized(text)
    return bool(_CORRECTION.search(msg) or _NO_MEMORY.search(_ASK_STYLE.sub('',msg)))
