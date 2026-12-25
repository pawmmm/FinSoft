"""Fetch a known funding set without expanding counterpart wallet ownership.

Solana checks finalized RPC signature inclusion and block time. Cardano checks
Koios transaction/block identity and index consistency; it is indexed evidence,
not a locally verified raw block/transaction-CBOR proof.
"""
import re

from .domain import IngestionError, Page, Record


def cardano_page(source, job, stream, transport, hashes):
    anchor = job['plan']['anchor']; records = []; after = stream['cursor'].get('after','')
    for tx_hash in hashes:
        values, fetch = transport.public('koios','/tx_info',body={
            '_tx_hashes':[tx_hash],'_inputs':True,'_metadata':True,'_assets':True,
            '_withdrawals':True,'_certs':True,'_scripts':True})
        if (not isinstance(values,list) or len(values)!=1 or not isinstance(values[0],dict)
                or values[0].get('tx_hash')!=tx_hash):
            raise IngestionError('transaction_missing','Koios did not confirm the referenced Cardano transaction.')
        value=values[0]; height=value.get('block_height')
        if (type(height) is not int or not 0<=height<=anchor['through_block']
                or not re.fullmatch(r'[0-9a-f]{64}',str(value.get('block_hash','')))
                or type(value.get('tx_timestamp')) is not int or value['tx_timestamp']<0):
            raise IngestionError('transaction_range','The Cardano transaction is outside its confirmed reference range.')
        blocks, block_fetch=transport.public('koios','/blocks',{'block_height':'eq.'+str(height)})
        if (not isinstance(blocks,list) or len(blocks)!=1 or not isinstance(blocks[0],dict)
                or blocks[0].get('hash')!=value['block_hash'] or blocks[0].get('block_height')!=height
                or blocks[0].get('block_time')!=value['tx_timestamp']
                or type(value.get('tx_block_index')) is not int or type(blocks[0].get('tx_count')) is not int
                or not 0<=value['tx_block_index']<blocks[0]['tx_count']):
            raise IngestionError('transaction_block_mismatch','The Cardano index transaction and containing block do not agree.')
        records.extend([Record('cardano_transaction',tx_hash,value,fetch,tx_hash,height),
                        Record('cardano_transaction_block',tx_hash,blocks[0],block_fetch,tx_hash,height)])
        after=tx_hash
    blocks,_=transport.public('koios','/blocks',{'block_height':'eq.'+str(anchor['through_block'])})
    if not isinstance(blocks,list) or len(blocks)!=1 or blocks[0].get('hash')!=anchor['block_hash']:
        raise IngestionError('reorg','The pinned Cardano block changed. Review a fresh verification batch.')
    return Page(records,{'after':after},not hashes,'indexed_known_cardano_funding_only',False)


def solana_page(source, job, stream, transport, hashes):
    anchor=job['plan']['anchor'];records=[];after=stream['cursor'].get('after','')
    for signature in hashes:
        value,fetch=transport.solana('getTransaction',[signature,{
            'encoding':'jsonParsed','commitment':'finalized','maxSupportedTransactionVersion':0}])
        if (not isinstance(value,dict) or value.get('transaction',{}).get('signatures',[None])[0]!=signature
                or type(value.get('slot')) is not int or not 0<=value['slot']<=anchor['slot']
                or type(value.get('blockTime')) is not int or value['blockTime']<0):
            raise IngestionError('transaction_missing','The referenced Solana transaction was not confirmed in the pinned range.')
        block,block_fetch=transport.solana('getBlock',[value['slot'],{
            'transactionDetails':'signatures','rewards':False,'commitment':'finalized','maxSupportedTransactionVersion':0}])
        if (not isinstance(block,dict) or not isinstance(block.get('signatures'),list)
                or signature not in block['signatures']
                or not re.fullmatch(r'[1-9A-HJ-NP-Za-km-z]{32,44}',str(block.get('blockhash','')))
                or block.get('blockTime')!=value['blockTime']):
            raise IngestionError('transaction_block_mismatch','The Solana transaction signature or time was not confirmed by its containing block.')
        records.extend([Record('solana_transaction',signature,value,fetch,signature,value['slot']),
                        Record('solana_transaction_block',signature,block,block_fetch,signature,value['slot'])])
        after=signature
    pinned,_=transport.solana('getBlock',[anchor['slot'],{
        'transactionDetails':'none','rewards':False,'commitment':'finalized','maxSupportedTransactionVersion':0}])
    if not isinstance(pinned,dict) or pinned.get('blockhash')!=anchor['block_hash']:
        raise IngestionError('reorg','The pinned Solana block changed. Review a fresh verification batch.')
    return Page(records,{'after':after},not hashes,'verified_known_solana_funding_only',False)
