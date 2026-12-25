"""Local scheduling estimates, independent of account limits and billed usage."""

import os

# The Infura plan's credits per second, from FINSOFT_INFURA_CREDITS_PER_SECOND; default: just under the free
# plan's published 500 (docs.infura.io/get-started/pricing). A rate-limit response still halves the pace
# (service._rate_feedback), so a setting above the plan's limit slows down rather than fails.
INFURA_CREDITS_PER_SECOND = int(os.environ.get("FINSOFT_INFURA_CREDITS_PER_SECOND") or 450)


def infura_credits(request):
    """Estimate each send/retry from secret-free request provenance.

    Official method weights: https://docs.infura.io/get-started/pricing/credit-cost/
    Reserving failed attempts is deliberately conservative; this is not billing.
    """
    if request.get('network') == 'solana':
        return 160
    if request.get('method') == 'eth_getLogs_batch':
        return sum(infura_credits(call) for call in request['calls'])
    return {'eth_getLogs': 255, 'eth_chainId': 5, 'trace_filter': 300,
            'debug_traceTransaction': 1000}.get(request.get('method'), 80)
