# story-p3-compliance：证件号派生列（hash/密文）绝不进任何序列化出口——
# 它们只服务于查重与解密，泄漏 hash 等于泄漏可离线碰撞的指纹。
# security-audit H2/M1：明文 id_number 列同样绝不默认出口——双写期该列仍被
# 填充，任何 serialize() 直出都会把完整证件号泄漏给前端/外部主体（保司端
# review 接口即因此整列裸奔）。需要展示的路径显式取 decrypted_id_number() 再
# 按主体脱敏/授权（企业端脱敏、保司端脱敏、admin 明文走带审计的受控导出）。
_EXCLUDED_COLUMNS = {"id_number", "id_number_hash", "id_number_cipher"}


def serialize(obj):
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns
            if c.name not in _EXCLUDED_COLUMNS}

def amount(value:float) -> float:
    return round(float(value or 0),2)
