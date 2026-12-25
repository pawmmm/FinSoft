"""Validated provider configurations. No URLs or credentials come from the UI."""
from typing import Literal
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .domain import NETWORKS


class Config(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class SolanaConfig(Config):
    network: Literal['solana'] = 'solana'
    scope: Literal['wallet', 'transactions'] = 'wallet'
    parent_source_id: str | None = Field(default=None, min_length=36, max_length=36)
    address: str | None = Field(default=None, pattern=r'^[1-9A-HJ-NP-Za-km-z]{32,44}$')

    @model_validator(mode='after')
    def source_scope(self):
        validate_reference_scope(self)
        return self


class TezosConfig(Config):
    network: Literal['tezos'] = 'tezos'
    address: str = Field(pattern=r'^(tz[1-4]|KT1)[1-9A-HJ-NP-Za-km-z]{33}$')


class UtxoConfig(Config):
    network: Literal['bitcoin', 'litecoin', 'bitcoin_cash', 'dash', 'zcash', 'digibyte']
    scope: Literal['wallet', 'transactions'] = 'wallet'
    parent_source_id: str | None = Field(default=None, min_length=36, max_length=36)
    address: str | None = Field(default=None, max_length=90)
    xpub: str | None = Field(default=None, max_length=120)
    script_type: Literal['legacy', 'nested_segwit', 'native_segwit'] = 'native_segwit'
    gap_limit: int = Field(default=20, ge=20, le=100, strict=True)
    initial_index: int = Field(default=0, ge=0, le=100000, strict=True)

    @model_validator(mode='after')
    def watch_only(self):
        if self.scope == 'transactions':
            if (self.network != 'bitcoin' or self.address is not None or self.xpub is not None
                    or self.parent_source_id is None or self.initial_index != 0):
                raise ValueError('Bitcoin transaction references require a parent source and no owned address or extended key')
            return self
        if self.parent_source_id is not None:
            raise ValueError('A wallet source cannot have a transaction-reference parent')
        if bool(self.address) == bool(self.xpub):
            raise ValueError('Provide one public address or one account extended public key')
        if self.xpub:
            if self.network not in ('bitcoin', 'litecoin', 'bitcoin_cash'):
                raise ValueError('Extended public-key discovery supports Bitcoin, Litecoin and Bitcoin Cash mainnet')
            from .watch_only import account_key
            try:
                account_key(self.xpub, self.network, self.script_type)
            except Exception:
                raise ValueError('Invalid watch-only extended public key') from None
        elif not re.fullmatch(r'[A-Za-z0-9:]{20,90}', self.address):
            raise ValueError('Invalid public address')
        elif self.network == 'zcash' and not re.fullmatch(r't[13][A-Za-z0-9]{33}', self.address):
            raise ValueError('Zcash requires an individual transparent mainnet address')
        elif self.network == 'digibyte':
            from embit import base58, bech32
            try:
                if self.address.startswith('dgb1'):
                    version, program = bech32.decode('dgb', self.address)
                    if version is None or program is None:
                        raise ValueError
                else:
                    decoded = base58.decode_check(self.address)
                    if len(decoded) != 21 or decoded[0] not in (5, 30, 63):
                        raise ValueError
            except Exception:
                raise ValueError('Invalid DigiByte mainnet address checksum') from None
        return self


class BlockchairConfig(UtxoConfig):
    network: Literal['litecoin', 'bitcoin_cash', 'dash']


class CryptoApisConfig(Config):
    network: Literal['litecoin', 'bitcoin_cash', 'dash', 'zcash']
    address: str | None = Field(default=None, pattern=r'^[A-Za-z0-9:]{20,90}$')
    xpub: str | None = Field(default=None, max_length=120)
    script_type: Literal['legacy', 'nested_segwit', 'native_segwit'] = 'native_segwit'
    gap_limit: int = Field(default=20, ge=20, le=100, strict=True)
    address_limit: int = Field(default=20, ge=20, le=10000, strict=True)
    page_size: int = Field(default=25, ge=1, le=50, strict=True)
    confirmation_lag: int = Field(default=6, ge=6, le=100, strict=True)
    prime_gap: bool = Field(default=False, strict=True)
    prime_limit: int | None = Field(default=None, ge=20, le=10000, strict=True)

    @model_validator(mode='after')
    def watch_only(self):
        if bool(self.address) == bool(self.xpub):
            raise ValueError('Provide one public address or one local account extended public key')
        if self.network == 'zcash' and (self.xpub or not re.fullmatch(r't[13][A-Za-z0-9]{33}', self.address or '')):
            raise ValueError('Zcash requires an individual transparent mainnet address')
        if self.xpub:
            from .watch_only import account_key
            try:
                account_key(self.xpub, self.network, self.script_type)
            except Exception:
                raise ValueError('Invalid watch-only extended public key or address type') from None
            if self.address_limit < self.gap_limit:
                raise ValueError('The address limit must allow at least one full discovery gap per branch')
            if self.prime_limit is not None and self.prime_limit > self.address_limit:
                raise ValueError('The indexing preparation bound must not exceed the address scan bound')
        return self


class CardanoConfig(Config):
    network: Literal['cardano'] = 'cardano'
    scope: Literal['wallet', 'transactions'] = 'wallet'
    parent_source_id: str | None = Field(default=None, min_length=36, max_length=36)
    address: str | None = Field(default=None, pattern=r'^addr1[023456789acdefghjklmnpqrstuvwxyz]{30,180}$')

    @field_validator('address')
    @classmethod
    def checksum(cls, value):
        if value is not None:
            from ..cardano_address import decode
            if 'payment_kind' not in decode(value):
                raise ValueError('A mainnet payment address is required')
        return value

    @model_validator(mode='after')
    def source_scope(self):
        validate_reference_scope(self)
        return self


def validate_reference_scope(config):
    if config.scope == 'wallet':
        if config.address is None or config.parent_source_id is not None:
            raise ValueError('A wallet source requires an address without a reference parent')
    elif config.address is not None or config.parent_source_id is None:
        raise ValueError('Transaction references require a parent source and no owned address')


class AlgorandConfig(Config):
    network: Literal['algorand'] = 'algorand'
    address: str = Field(pattern=r'^[A-Z2-7]{58}$')

    @field_validator('address')
    @classmethod
    def checksum(cls, value):
        import base64
        import hashlib
        try:
            raw = base64.b32decode(value + '=' * ((-len(value)) % 8))
        except ValueError:
            raise ValueError('Invalid Algorand public address') from None
        if len(raw) != 36 or raw[-4:] != hashlib.new('sha512_256', raw[:32]).digest()[-4:]:
            raise ValueError('Invalid Algorand public address checksum')
        return value


class CosmosConfig(Config):
    network: Literal['cosmos'] = 'cosmos'
    chain_id: Literal['cosmoshub-1', 'cosmoshub-2', 'cosmoshub-3', 'cosmoshub-4'] = 'cosmoshub-4'
    address: str = Field(pattern=r'^cosmos1[023456789acdefghjklmnpqrstuvwxyz]{38}$')

    @field_validator('address')
    @classmethod
    def checksum(cls, value):
        from embit.bech32 import Encoding, bech32_decode, convertbits
        encoding, prefix, words = bech32_decode(value)
        raw = convertbits(words, 5, 8, False) if words is not None else None
        if prefix != 'cosmos' or encoding != Encoding.BECH32 or raw is None or len(raw) != 20:
            raise ValueError('Invalid Cosmos Hub public address checksum')
        return value


class ThorchainConfig(Config):
    network: Literal['thorchain'] = 'thorchain'
    address: str = Field(pattern=r'^thor1[023456789acdefghjklmnpqrstuvwxyz]{38}$')
    eras: list[Literal['thorchain-mainnet-v1', 'thorchain-1']] = Field(
        default_factory=lambda: ['thorchain-mainnet-v1', 'thorchain-1'], min_length=1, max_length=2)
    from_height: int = Field(default=0, ge=0, le=2**53-1, strict=True)
    confirmation_lag: int = Field(default=2, ge=2, le=100, strict=True)

    @field_validator('address')
    @classmethod
    def checksum(cls, value):
        from embit.bech32 import Encoding, bech32_decode, convertbits
        encoding, prefix, words = bech32_decode(value)
        raw = convertbits(words, 5, 8, False) if words is not None else None
        if encoding != Encoding.BECH32 or prefix != 'thor' or raw is None or len(raw) != 20:
            raise ValueError('Invalid THORChain mainnet address checksum')
        return value

    @field_validator('eras')
    @classmethod
    def unique_eras(cls, value):
        if len(value) != len(set(value)):
            raise ValueError('Choose each mainnet era once')
        return sorted(value, key=lambda x: x == 'thorchain-1')


class ManualConfig(Config):
    """An account whose transactions are entered by hand (no feed)."""
    network: str = Field(min_length=1, max_length=60)
    reason: str = Field(min_length=1, max_length=500)
    address: str | None = Field(default=None, max_length=1000)


class HyperliquidConfig(Config):
    network: Literal['hyperliquid'] = 'hyperliquid'
    address: str = Field(pattern=r'^0x[0-9a-fA-F]{40}$')

    @field_validator('address')
    @classmethod
    def lower(cls, value):
        return value.lower()


CONFIGS = {'thorchain': ThorchainConfig,
           'solana': SolanaConfig, 'tezos': TezosConfig, 'utxo': UtxoConfig,
           'blockchair': BlockchairConfig, 'cryptoapis': CryptoApisConfig,
           'cardano': CardanoConfig, 'algorand': AlgorandConfig, 'cosmos': CosmosConfig, 'hyperliquid': HyperliquidConfig,
           'manual': ManualConfig}
