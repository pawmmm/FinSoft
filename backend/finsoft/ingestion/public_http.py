"""Fixed public data hosts and read routes; never accepts a URL or a write method."""
import re

BLOCKSCOUT = {
    'ethereum': 'eth.blockscout.com', 'base': 'base.blockscout.com',
    'optimism': 'explorer.optimism.io', 'arbitrum': 'arbitrum.blockscout.com',
    'polygon': 'polygon.blockscout.com', 'zksync': 'zksync.blockscout.com',
    'mantle': 'explorer.mantle.xyz', 'manta-pacific': 'pacific-explorer.manta.network',
}


def endpoint(service, path, body):
    if not isinstance(path, str) or len(path) > 1000:
        raise ValueError('Invalid public read path')
    host, prefix, pattern, method, text = '', '', '', 'GET', False
    if service == 'tzkt':
        host, prefix = 'api.tzkt.io', '/v1'
        pattern = r'/(?:head|blocks/[0-9]{1,12}|accounts/(?:tz[1-4]|KT1)[1-9A-HJ-NP-Za-km-z]{33}(?:/operations)?|tokens/transfers)'
    elif service == 'koios':
        host, prefix, method = 'api.koios.rest', '/api/v1', 'POST' if body is not None else 'GET'
        pattern = r'/(?:tip|blocks|address_info|address_txs|tx_info|account_addresses|account_rewards|account_info)'
        if (path in ('/tip', '/blocks')) != (method == 'GET'):
            raise ValueError('Unsupported Koios read method')
    elif service in ('esplora', 'esplora_digibyte', 'esplora_litecoin'):
        host = {'esplora': 'blockstream.info', 'esplora_digibyte': 'digiexplorer.info', 'esplora_litecoin': 'litecoinspace.org'}[service]
        prefix = '/api'
        pattern = r'/(?:blocks/tip/height|block-height/[0-9]{1,12}|address/[A-Za-z0-9]{20,90}(?:/txs/chain(?:/[0-9a-f]{64})?)?)'
        text = path.startswith(('/blocks/', '/block-height/'))
        if service == 'esplora':
            pattern = r'/(?:blocks/tip/height|block-height/[0-9]{1,12}|address/[A-Za-z0-9]{20,90}(?:/txs/chain(?:/[0-9a-f]{64})?)?|tx/[0-9a-f]{64}(?:/(?:hex|merkle-proof))?|block/[0-9a-f]{64}/header)'
            text = text or path.endswith(('/hex', '/header'))
    elif service == 'algorand':
        host = 'mainnet-idx.4160.nodely.dev'
        pattern = r'/(?:health|v2/blocks/[0-9]{1,16}|v2/accounts/[A-Z2-7]{58}(?:/transactions)?)'
    elif service.startswith('cosmos:'):
        chain = service.split(':', 1)[1]
        if re.fullmatch(r'cosmoshub-[1-4]', chain):
            host = 'rpc.' + chain + '-archive.citizenweb3.com'
            pattern = r'/(?:status|block|tx_search)'
    elif service.startswith('thorchain:'):
        mode = service.split(':', 1)[1]
        host = 'gateway.liquify.com'
        if mode in ('rpc-v1', 'rpc-current'):
            prefix = '/chain/thorchain_v1_rpc' if mode == 'rpc-v1' else '/chain/thorchain_rpc'
            pattern = r'/(?:status|block|block_results|tx_search|tx|abci_query)'
        elif mode == 'api':
            prefix = '/chain/thorchain_api'
            pattern = r'/(?:cosmos/(?:bank/v1beta1/balances|auth/v1beta1/accounts)/thor1[023456789acdefghjklmnpqrstuvwxyz]{38}|thorchain/tx/(?:details/|status/)?[A-Fa-f0-9]{64})'
        elif mode == 'midgard':
            prefix = '/chain/thorchain_midgard'
            pattern = r'/v2/(?:actions|health)'
    elif service == 'haskoin_bch':
        host, prefix = 'api.haskoin.com', '/bch'
        pattern = r'/(?:block/best|block/height/[0-9]{1,9}|address/(?:balances|transactions)|transaction/[0-9a-f]{64})'
    elif service == 'blockchair':
        host = 'api.blockchair.com'
        pattern = r'/(?:litecoin|bitcoin-cash|dash|zcash)/(?:stats|dashboards/address/[A-Za-z0-9:]{20,90}|dashboards/transaction/[0-9a-f]{64})'
    elif service == 'hyperliquid':
        host, pattern, method = 'api.hyperliquid.xyz', r'/info', 'POST'
        if not isinstance(body, dict) or body.get('type') not in {
            'userFillsByTime', 'userFunding', 'userNonFundingLedgerUpdates',
            'delegatorHistory', 'delegatorRewards', 'clearinghouseState', 'spotClearinghouseState'}:
            raise ValueError('Only public Hyperliquid account reads are permitted')
        if not re.fullmatch(r'0x[0-9a-f]{40}', str(body.get('user', ''))):
            raise ValueError('A public account address is required')
    elif service == 'routescan':
        host = 'api.routescan.io'
        pattern = r'/v2/network/mainnet/evm/[0-9]{1,12}/etherscan/api'
    elif service.startswith('blockscout:'):
        host = BLOCKSCOUT.get(service.split(':', 1)[1], '')
        pattern = r'/api/v2/(?:addresses/0x[0-9a-f]{40}(?:/(?:transactions|internal-transactions|token-transfers))?|blocks/[0-9]{1,12})'
    if not host or not re.fullmatch(pattern, path) or (method == 'GET' and body is not None):
        raise ValueError('Only supported public read routes are permitted')
    return 'https://' + host + prefix + path, method, text
