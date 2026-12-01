package com.xbb.baojing.common;

import org.junit.jupiter.api.Test;

import java.util.Base64;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * story-p3b：钉死 Java 侧证件号加密与 Python 侧
 * {@code backend/core/id_number.py} 的**逐字节**一致性。
 *
 * <p>为什么不能只做 Java 内部 round-trip：自己加密自己解密永远自洽，哪怕
 * 字节序、密钥切分、HMAC 覆盖范围全都和 Python 不一样也照样"通过"。而
 * 真实后果是 Java 写进 insured_people.id_number_cipher 的行，Python 永远
 * 解不开——写入期无感、读取期才炸的静默数据损坏。所以这里用的是 Python
 * **真实产出**的向量（下方常量由 backend/core/id_number.py 在
 * ID_ENCRYPTION_KEY 取开发缺省值时生成）。
 *
 * <p>覆盖的两个方向：
 * <ul>
 *   <li><b>Python → Java</b>：直接解 Python 的密文常量（自动、每次 mvn test
 *       都跑）。这一条同时证明了密钥派生、前 16/后 16 切分、8 字节大端时间戳
 *       偏移、HMAC 覆盖范围、PKCS7 填充全部与 Python 对齐。</li>
 *   <li><b>Java → Python</b>：Java 产出的 token 用的是与上一条同一套布局代码，
 *       这里断言其结构（版本字节、长度、base64 字母表）。这个方向在落地时
 *       已用真实 Python 解密**实测通过**，复验方式见
 *       {@code docs/ai-handoffs/openapi-p3b-drop-plaintext.md}：
 *       把 javaEncryptedTokenIsStructurallyFernet 打印出的 token 喂给
 *       {@code python3 -c "from backend.core.id_number import id_decrypt; ..."}。</li>
 * </ul>
 *
 * <p>本测试在设置了 ID_ENCRYPTION_KEY 环境变量时自动跳过——向量是按开发
 * 缺省密钥生成的，换了密钥必然解不开，那不是回归。
 */
class IdNumberCryptoParityTest {

    /** Python: id_encrypt("11010519491231002X")，开发缺省密钥。 */
    private static final String PY_CIPHER_A =
            "gAAAAABrDmiMZCQyv7nvu7Pe4zvqoyJy_GmQLhAMsCIqnCvr9xdBEsdq5irwrm4_"
            + "3J3H_DKQ4GupLDTMuwZbBTMbD1RhFoZjcUVbiIegNCH7l26JycqF1Js=";
    private static final String RAW_A = "11010519491231002X";
    private static final String HASH_A =
            "62b6cdf1a4c36e5c637ce673b6732d99b0243263baa151218f619d5858087f99";

    /** Python: id_encrypt("440524188001010014")。 */
    private static final String PY_CIPHER_B =
            "gAAAAABrDmiMMDs7hSXgjN9Cq0U5MhcWkRuquTkQn_MnhxLKEgFbkSiM2lpVRHtP"
            + "fDS24i4MqxG6ni1HjZxG2gS9_C9LKFjr_LuCU8BXZFzypB0Nr4BgowY=";
    private static final String RAW_B = "440524188001010014";
    private static final String HASH_B =
            "45cade958bc70b4cd6429a194379a34ef360f2479ae7d2df4959b1a0dd529320";

    /** Python: id_encrypt("") —— 空号也是一条真实密文，不是空串。 */
    private static final String PY_CIPHER_EMPTY =
            "gAAAAABrDmiMGVwxOTPGxCjM4BN2GowlF1u8B_4kks__DuuzwcxGLiVcKLFRAzud"
            + "a-XGizldCC4ehSOVt4OM8h-UpetSCbXo2Q==";
    /** Python: id_hash("") —— 刻意**不**特判空串，两边必须都返回真实摘要。 */
    private static final String HASH_EMPTY =
            "da09055372306d00a97ca1045aff1f74f9e6865f936f6fe112c13feab90e7d37";

    private static void requireDevKey() {
        String env = System.getenv("ID_ENCRYPTION_KEY");
        assumeTrue(env == null || env.isBlank(),
                "设置了 ID_ENCRYPTION_KEY，跳过：parity 向量是按开发缺省密钥生成的");
    }

    @Test
    void javaDecryptsPythonCipher() {
        requireDevKey();
        assertEquals(RAW_A, IdNumberCrypto.decrypt(PY_CIPHER_A));
        assertEquals(RAW_B, IdNumberCrypto.decrypt(PY_CIPHER_B));
        assertEquals("", IdNumberCrypto.decrypt(PY_CIPHER_EMPTY));
    }

    @Test
    void idHashMatchesPythonDigest() {
        requireDevKey();
        assertEquals(HASH_A, IdNumberCrypto.idHash(RAW_A));
        assertEquals(HASH_B, IdNumberCrypto.idHash(RAW_B));
        assertEquals(HASH_EMPTY, IdNumberCrypto.idHash(""));
        // normalise 也必须一致：首尾空白与小写 x 归一后同号同摘要。
        assertEquals(HASH_A, IdNumberCrypto.idHash("  11010519491231002x  "));
        assertEquals(HASH_EMPTY, IdNumberCrypto.idHash(null));
    }

    @Test
    void maskMatchesPythonOnBothCalibres() {
        // 内部口径前 6 后 4；对外口径前 3 后 4。
        assertEquals("110105********002X", IdNumberCrypto.mask(RAW_A));
        assertEquals("440524********0014", IdNumberCrypto.mask(RAW_B));
        assertEquals("110***********002X", IdNumberCrypto.maskOpenapi(RAW_A));
        assertEquals("440***********0014", IdNumberCrypto.maskOpenapi(RAW_B));
        assertEquals("", IdNumberCrypto.mask(""));
        assertEquals("", IdNumberCrypto.maskOpenapi(""));
        // Python 的边界：长度 < 10 才全打码，正好 10 位原样返回（见 mask 注释）。
        assertEquals("*********", IdNumberCrypto.mask("123456789"));
        assertEquals("1234567890", IdNumberCrypto.mask("1234567890"));
    }

    @Test
    void javaEncryptedTokenIsStructurallyFernet() {
        requireDevKey();
        String token = IdNumberCrypto.encrypt(RAW_A);
        // 打印出来，便于按类注释里的方式复验 Java → Python 方向。
        System.out.println("[parity] java-encrypted token for " + RAW_A + ": " + token);

        byte[] raw = Base64.getUrlDecoder().decode(token);
        assertEquals((byte) 0x80, raw[0], "Fernet 版本字节必须是 0x80");
        // 1 + 8 + 16 + 32 = 57 字节固定开销，密文体是 16 的整数倍（AES 块）。
        assertEquals(0, (raw.length - 57) % 16,
                "密文体长度必须是 AES 块大小的整数倍，实际总长 " + raw.length);
        assertTrue(token.endsWith("="), "Python urlsafe_b64encode 带填充，Java 侧也必须带");
        assertEquals(RAW_A, IdNumberCrypto.decrypt(token));
    }

    @Test
    void sameValueEncryptsDifferentlyEveryTime() {
        requireDevKey();
        // 随机 IV：同号两次密文不同，否则密文列本身就成了查重用的等值索引，
        // 等于把「谁和谁是同一个人」泄露给拿到库的人。
        assertNotEquals(IdNumberCrypto.encrypt(RAW_A), IdNumberCrypto.encrypt(RAW_A));
        // 而 hash 必须稳定——查重靠它。
        assertEquals(IdNumberCrypto.idHash(RAW_A), IdNumberCrypto.idHash(RAW_A));
    }

    @Test
    void tamperedCipherIsRejectedNotSilentlyWrong() {
        requireDevKey();
        // 翻掉密文体最后一个字节（HMAC 之前），必须被 HMAC 拦住。
        byte[] raw = Base64.getUrlDecoder().decode(PY_CIPHER_A);
        raw[raw.length - 33] ^= 0x01;
        String tampered = Base64.getUrlEncoder().encodeToString(raw);
        assertThrows(IllegalArgumentException.class, () -> IdNumberCrypto.decrypt(tampered));

        assertThrows(IllegalArgumentException.class, () -> IdNumberCrypto.decrypt("not-base64!!"));
        assertThrows(IllegalArgumentException.class, () -> IdNumberCrypto.decrypt(""));
        // 版本字节不对也要明确报错，而不是当成合法输入去解。
        byte[] wrongVersion = Base64.getUrlDecoder().decode(PY_CIPHER_A);
        wrongVersion[0] = (byte) 0x81;
        String badVersion = Base64.getUrlEncoder().encodeToString(wrongVersion);
        assertThrows(IllegalArgumentException.class, () -> IdNumberCrypto.decrypt(badVersion));

        assertDoesNotThrow(() -> IdNumberCrypto.decrypt(PY_CIPHER_A));
    }
}
