package com.xbb.baojing.common;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Base64;
import java.util.Locale;

import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.IvParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * story-p3b：证件号派生列在 Java 镜像里的唯一入口，与 Python 侧
 * {@code backend/core/id_number.py}（结构与行为的权威）逐函数对应。
 *
 * <p>背景：P3（Alembic e5f8a1c3d7b2）给 insured_people 加了
 * id_number_hash（keyed HMAC-SHA256，查重/等值检索用）与 id_number_cipher
 * （Fernet 密文，展示/导出用）；p3b（a3c7e1b9d402）把明文列彻底 DROP。
 * 所以本镜像里「按证件号找人」只能走 hash，「拿到全号」只能解密。
 *
 * <p><b>为什么敢在这里手写 Fernet</b>：Fernet 是有公开规范的固定格式
 * （version 0x80 ‖ 8 字节大端时间戳 ‖ 16 字节 IV ‖ AES-128-CBC/PKCS7 密文
 * ‖ 32 字节 HMAC-SHA256，整体 urlsafe-base64 带填充），不是自创拼装。
 * 真正的风险不是"写不出来"，而是"写出来了但和 Python 差一个字节，写入期
 * 发现不了、读取期才炸"。所以 {@code IdNumberCryptoParityTest} 用**双向**
 * 真实向量把这件事钉死：Python 加密 → Java 解密、Java 加密 → Python 解密，
 * 以及两边 id_hash / mask 的逐字节比对。只做 Java 内部 round-trip 是不够的
 * ——自己加密自己解密，永远自洽。
 *
 * <p>改动本类任何常量或字节序，必须重跑那个 parity 测试；它失败就意味着
 * Java 会写出 Python 读不回来的行，等于静默的数据损坏。
 */
public final class IdNumberCrypto {

    private static final byte VERSION = (byte) 0x80;
    private static final int IV_LEN = 16;
    private static final int HMAC_LEN = 32;
    /** version(1) + timestamp(8) + iv(16) + hmac(32)：合法 token 的最小长度。 */
    private static final int OVERHEAD = 1 + 8 + IV_LEN + HMAC_LEN;

    private static final SecureRandom RANDOM = new SecureRandom();

    private IdNumberCrypto() {}

    /** Python: _normalise(value) —— strip + upper。两边必须完全一致。 */
    public static String normalise(String value) {
        return value == null ? "" : value.strip().toUpperCase(Locale.ROOT);
    }

    /**
     * Python: id_hash(value) —— HMAC-SHA256(key=ID_ENCRYPTION_KEY,
     * msg=normalise(value)) 的小写十六进制。
     *
     * <p>这里**不**对空串特判：Python 的 id_hash("") 同样返回一个真实摘要。
     * 「空号 → 两列都清空」是写入侧的约定（Python 的
     * _IdNumberAccessor.__set__、本项目的 InsuredPerson.setIdNumber），
     * 不是 hash 函数的约定——两处混在一起，会让「按空号查重」在两种运行时
     * 下得出不同结果。
     */
    public static String idHash(String value) {
        byte[] raw = hmac(secretBytes(), normalise(value).getBytes(StandardCharsets.UTF_8));
        StringBuilder sb = new StringBuilder(raw.length * 2);
        for (byte b : raw) sb.append(String.format("%02x", b));
        return sb.toString();
    }

    /** Python: id_encrypt(value) —— Fernet 密文（含随机 IV，同号每次不同）。 */
    public static String encrypt(String value) {
        byte[] plain = normalise(value).getBytes(StandardCharsets.UTF_8);
        byte[] iv = new byte[IV_LEN];
        RANDOM.nextBytes(iv);
        byte[] body = aes(Cipher.ENCRYPT_MODE, iv, plain);

        ByteBuffer basic = ByteBuffer.allocate(1 + 8 + IV_LEN + body.length);
        basic.put(VERSION)
             .putLong(System.currentTimeMillis() / 1000L)   // 8 字节大端
             .put(iv)
             .put(body);
        byte[] signed = basic.array();

        ByteBuffer token = ByteBuffer.allocate(signed.length + HMAC_LEN);
        token.put(signed).put(hmac(signKey(), signed));
        return Base64.getUrlEncoder().encodeToString(token.array());
    }

    /**
     * Python: id_decrypt(token)。
     *
     * <p>与 Python 的 Fernet.decrypt(ttl=None) 一致：校验版本与 HMAC，但
     * **不**校验时间戳过期——证件号密文是长期存储，不是会话令牌。
     */
    public static String decrypt(String token) {
        byte[] raw;
        try {
            raw = Base64.getUrlDecoder().decode(token);
        } catch (IllegalArgumentException e) {
            throw new IllegalArgumentException("证件号密文不是合法的 urlsafe-base64", e);
        }
        if (raw.length < OVERHEAD) {
            throw new IllegalArgumentException("证件号密文长度不足，无法解析");
        }
        if (raw[0] != VERSION) {
            throw new IllegalArgumentException(
                    "证件号密文版本不是 Fernet 0x80，实际 0x"
                    + String.format("%02x", raw[0]));
        }
        int bodyEnd = raw.length - HMAC_LEN;
        byte[] signed = Arrays.copyOfRange(raw, 0, bodyEnd);
        byte[] mac = Arrays.copyOfRange(raw, bodyEnd, raw.length);
        // 定时安全比较：MessageDigest.isEqual 不会在首个不同字节处提前返回。
        if (!MessageDigest.isEqual(mac, hmac(signKey(), signed))) {
            throw new IllegalArgumentException(
                    "证件号密文 HMAC 校验失败（密钥不匹配或密文被篡改）");
        }
        byte[] iv = Arrays.copyOfRange(raw, 9, 9 + IV_LEN);
        byte[] body = Arrays.copyOfRange(raw, 9 + IV_LEN, bodyEnd);
        return new String(aes(Cipher.DECRYPT_MODE, iv, body), StandardCharsets.UTF_8);
    }

    /**
     * Python: mask_id_number(value) —— 内部审计口径，前 6 后 4。
     *
     * <p>注意边界条件照抄 Python：长度 <b>小于 10</b> 才全打码；正好 10 位时
     * 走前 6 后 4 分支，中间填 0 个星号，于是原样返回。这个行为看着别扭，
     * 但两边必须一致——真实 18 位身份证走不到这个分支。
     */
    public static String mask(String value) {
        String raw = normalise(value);
        if (raw.length() < 10) return "*".repeat(raw.length());
        return raw.substring(0, 6) + "*".repeat(raw.length() - 10)
                + raw.substring(raw.length() - 4);
    }

    /** Python: mask_id_number_openapi(value) —— 对外口径，前 3 后 4。 */
    public static String maskOpenapi(String value) {
        String raw = normalise(value);
        if (raw.isEmpty()) return "";
        if (raw.length() < 8) return "*".repeat(raw.length());
        return raw.substring(0, 3) + "*".repeat(raw.length() - 7)
                + raw.substring(raw.length() - 4);
    }

    // --- 密钥派生：与 Python _fernet() 等价 ---------------------------------
    //
    // Python: Fernet(base64.urlsafe_b64encode(sha256(ID_ENCRYPTION_KEY)))
    // Fernet 把那 32 字节切成前 16 签名 + 后 16 加密。这里直接取 sha256 的
    // 原始字节，省掉 base64 编解码这一步往返（结果等价）。

    private static byte[] keyMaterial() {
        try {
            return MessageDigest.getInstance("SHA-256").digest(secretBytes());
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException("SHA-256 不可用", e);
        }
    }

    private static byte[] signKey() {
        return Arrays.copyOfRange(keyMaterial(), 0, 16);
    }

    private static byte[] encKey() {
        return Arrays.copyOfRange(keyMaterial(), 16, 32);
    }

    private static byte[] hmac(byte[] key, byte[] message) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(message);
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException("HmacSHA256 计算失败", e);
        }
    }

    private static byte[] aes(int mode, byte[] iv, byte[] input) {
        try {
            // PKCS5Padding 在 JCE 里对 AES 等同于规范所说的 PKCS7。
            Cipher cipher = Cipher.getInstance("AES/CBC/PKCS5Padding");
            cipher.init(mode, new SecretKeySpec(encKey(), "AES"), new IvParameterSpec(iv));
            return cipher.doFinal(input);
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException("证件号 AES-CBC 运算失败", e);
        }
    }

    private static byte[] secretBytes() {
        String key = System.getenv("ID_ENCRYPTION_KEY");
        if (key == null || key.isBlank()) {
            // 必须与 Python 侧 core/config.py 的 _DEV_ID_KEY 逐字节一致——
            // 两边缺省值不同，同一个证件号会算出不同的 id_number_hash，
            // 查重就从「拦住重复」变成「放过重复」，密文也互相解不开。
            key = "dev-only-id-key-change-me-0000000000000000000";
        }
        return key.getBytes(StandardCharsets.UTF_8);
    }
}
