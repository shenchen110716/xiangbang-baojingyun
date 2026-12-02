package com.xbb.baojing.common;

import java.util.List;

/**
 * 职业等级词表——Java 侧的唯一来源，逐字对齐 {@code backend/core/occupation.py}。
 *
 * <p>两层结构，和 Python 侧同一个不变量：
 * <ol>
 *   <li>{@link #PRICEABLE} 四个<b>定价档位</b>——唯一能查分档价的键，顺序即风险递增顺序。</li>
 *   <li>{@link #PENDING}「待定」是<b>待审岗位的状态值</b>，不是档位。它不在
 *       {@code PRICEABLE} 里，这个「不在」就是不变量：拿「待定」去定价必须失败，
 *       而不是悄悄按基准价算。</li>
 * </ol>
 *
 * <p>为什么要有这个类而不是让各处写字面量：改动前 Java 侧根本没有词表概念，
 * {@code V1__baseline.sql} 的默认值还停在已经废弃的 {@code '3类'}，而
 * {@code PricingService.planPriceForClass} 对任何查不到的值一律回落基准价——
 * 两边一叠加，一个拼错的等级就能变成一张金额错误、却没人报错的账单。
 * Python 侧已于 2026-12-02 统一（Alembic {@code b8f3c6d9e41a} 三张表加了 CHECK），
 * 这里是它的 Java 对应物。
 */
public final class OccupationClass {

    /** 四个定价档位，顺序即风险递增顺序。只有这四个值能查分档价。 */
    public static final List<String> PRICEABLE = List.of("1-3类", "4类", "5类", "超5类");

    /** 待审岗位的状态值，<b>不是</b>档位——定价时必定失败。 */
    public static final String PENDING = "待定";

    /** 业务表 occupation_class 列允许出现的全部取值（四档 + 待定）。 */
    public static final List<String> ASSIGNABLE = List.of("1-3类", "4类", "5类", "超5类", PENDING);

    private OccupationClass() {}

    /** 去空白后的规范值；null 归一为空串，方便调用方只判一次。 */
    public static String normalize(String value) {
        return value == null ? "" : value.trim();
    }

    /** 这个值能不能用来查分档价。「待定」、空值、任何词表外的值都返回 false。 */
    public static boolean isPriceable(String value) {
        return PRICEABLE.contains(normalize(value));
    }
}
