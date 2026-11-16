"""Owner-only visual proposal receipts, never permissions or automatic approval.

A 'wants to add' event is surfaced after validation commits a NEW proposal. Invalid,
duplicate or cancelled writes do not pretend that a node was added. No fact text
or evidence is copied to the desktop popup.
"""
from __future__ import annotations


def publish_node_notice(app, receipt):
    if (not isinstance(receipt, dict) or receipt.get('ok') is not True
            or receipt.get('created') is not True):
        return None
    identifier = receipt.get('proposal_id', receipt.get('id'))
    if type(identifier) is not int or identifier < 1:
        return None
    status = receipt.get('status')
    if status == 'pending' and receipt.get('pending') is True:
        title = 'Novo nó sugerido · aguarda sua revisão'
    elif status == 'approved' and receipt.get('memory_active') is True:
        title = 'Memória aprovada · contexto atualizado'
    else:
        return None
    notices = getattr(app, 'completion_notices', None)
    if notices is None:
        return None
    item = notices.record('node-proposal:' + str(identifier), title)
    if item is None:
        return None
    # This flag is presentation-only, never an approval or private candidate body.
    item['pending_review'] = status == 'pending'
    from compact_popup import show_notice
    show_notice(app, item, compact_only=False)
    return item
