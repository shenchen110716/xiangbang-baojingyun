package com.xbb.baojing.plan;

import com.xbb.baojing.common.OccupationClass;
import com.xbb.baojing.common.PricingUnavailableException;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 钉死 {@link PricingService#planPriceForClass} 不再「查不到分档价就静默回落基准价」。
 *
 * <p><b>这个测试存在的理由</b>：改动前这个方法是
 * <pre>
 *   PlanTier tier = planTierMapper.findActiveTier(plan.getId(), occupationClass);
 *   if (tier != null) return tier.getPrice();
 *   return plan.getPrice();          // ← 查不到就按基准价
 * </pre>
 * 于是「这个产品不分档」和「这个产品分档了、但偏偏缺这个人的档」被当成同一件事，
 * 后者按基准价出账，价差没有任何人知道。Python 侧同一个 bug 已于 2026-12-02 修掉
 * 并上线（{@code backend/services/pricing.py::plan_price_for_class}，Alembic
 * {@code b8f3c6d9e41a}）；本文件是它在 Java 侧的回归守卫。
 *
 * <p>红→绿自检方式：把 {@code priceOrError} 里第 4 行（缺这一档 → 报错）改回
 * {@code return new PriceOrError(base, "")}，{@link #missingTierForThisClassMustFailLoudly}
 * 必须变红。
 */
class OccupationClassPricingTest {

    /** 固定桩：按 (planId, class) 返回分档价；不碰数据库。 */
    private static class StubTierMapper implements PlanTierMapper {
        private final List<PlanTier> tiers = new ArrayList<>();

        StubTierMapper withTier(int planId, String occupationClass, double price) {
            PlanTier t = new PlanTier();
            t.setPlanId(planId);
            t.setOccupationClass(occupationClass);
            t.setPrice(price);
            t.setStatus("active");
            tiers.add(t);
            return this;
        }

        @Override public List<PlanTier> search(Integer planId) { return tiers; }

        @Override public PlanTier findActiveTier(Integer planId, String occupationClass) {
            return tiers.stream()
                    .filter(t -> t.getPlanId().equals(planId)
                            && t.getOccupationClass().equals(occupationClass)
                            && "active".equals(t.getStatus()))
                    .findFirst().orElse(null);
        }

        @Override public int countActiveTiers(Integer planId) {
            return (int) tiers.stream()
                    .filter(t -> t.getPlanId().equals(planId) && "active".equals(t.getStatus()))
                    .count();
        }

        @Override public int insert(PlanTier t) { tiers.add(t); return 1; }
    }

    private static InsurancePlan plan(double basePrice) {
        InsurancePlan p = new InsurancePlan();
        p.setId(7);
        p.setName("测试意外险");
        p.setPrice(basePrice);
        return p;
    }

    // ---------- 这条就是被修掉的那个计费错误 ----------

    @Test
    void missingTierForThisClassMustFailLoudly() {
        // 产品配了「1-3类」的分档价 80，但这个人是「5类」——该档没配。
        PricingService pricing = new PricingService(new StubTierMapper().withTier(7, "1-3类", 80));

        PricingUnavailableException failure = assertThrows(PricingUnavailableException.class,
                () -> pricing.planPriceForClass(plan(100), "5类"));

        assertEquals(409, failure.getStatus(), "定价失败必须是 409（请求合法，冲突在服务端定价配置）");
        assertTrue(failure.getMessage().contains("缺少分档价格"), "报错要说清是缺分档价：" + failure.getMessage());
        assertTrue(failure.getMessage().contains("5类"), "报错要说清缺的是哪一档：" + failure.getMessage());
        assertTrue(failure.getMessage().contains("测试意外险"), "报错要说清是哪个产品：" + failure.getMessage());
    }

    @Test
    void missingTierMustNotSilentlyReturnBasePrice() {
        // 同一场景的正面表述：绝不能拿到 100（基准价）。改动前这里返回的正是 100。
        PricingService pricing = new PricingService(new StubTierMapper().withTier(7, "1-3类", 80));
        try {
            double price = pricing.planPriceForClass(plan(100), "5类");
            throw new AssertionError("缺分档价时竟然算出了价格 " + price + "（基准价静默回落的 bug 回来了）");
        } catch (PricingUnavailableException expected) {
            // 正是期望行为
        }
    }

    // ---------- 合法形态不能被误伤 ----------

    @Test
    void planWithNoTiersAtAllUsesBasePrice() {
        // 产品完全不分档：基准价就是它的价，这是合法形态，不报错。
        PricingService pricing = new PricingService(new StubTierMapper());
        assertEquals(100.0, pricing.planPriceForClass(plan(100), "5类"),
                "不分档的产品必须照常按基准价定价，否则会把正常业务打挂");
    }

    @Test
    void matchingTierWins() {
        PricingService pricing = new PricingService(
                new StubTierMapper().withTier(7, "1-3类", 80).withTier(7, "5类", 260));
        assertEquals(260.0, pricing.planPriceForClass(plan(100), "5类"));
        assertEquals(80.0, pricing.planPriceForClass(plan(100), "1-3类"));
    }

    // ---------- 未定级 / 词表外的值 ----------

    @Test
    void pendingClassIsNeverPriceable() {
        // 「待定」是待审岗位的状态值，不是档位。即使产品不分档也必须报错——
        // 否则一个还没定类的人就被悄悄按基准价收了钱。
        PricingService noTiers = new PricingService(new StubTierMapper());
        PricingService withTiers = new PricingService(new StubTierMapper().withTier(7, "1-3类", 80));
        for (PricingService pricing : List.of(noTiers, withTiers)) {
            PricingUnavailableException failure = assertThrows(PricingUnavailableException.class,
                    () -> pricing.planPriceForClass(plan(100), OccupationClass.PENDING));
            assertTrue(failure.getMessage().contains("职业类别未确定"), failure.getMessage());
        }
    }

    @Test
    void blankAndUnknownClassesFail() {
        PricingService pricing = new PricingService(new StubTierMapper().withTier(7, "1-3类", 80));
        // "3类" 是已废弃的历史值（V1__baseline.sql 的旧默认值），它不在新词表里。
        for (String bad : List.of("", "   ", "3类", "6类", "一类")) {
            assertThrows(PricingUnavailableException.class,
                    () -> pricing.planPriceForClass(plan(100), bad), "不该能用「" + bad + "」定价");
        }
        assertThrows(PricingUnavailableException.class, () -> pricing.planPriceForClass(plan(100), null));
    }

    @Test
    void whitespaceAroundAValidClassStillPrices() {
        PricingService pricing = new PricingService(new StubTierMapper().withTier(7, "4类", 150));
        assertEquals(150.0, pricing.planPriceForClass(plan(100), "  4类  "), "前后空白不该让人定不出价");
    }

    // ---------- 人员标识前缀 ----------

    @Test
    void subjectPrefixNamesWhoCannotBePriced() {
        PricingService pricing = new PricingService(new StubTierMapper().withTier(7, "1-3类", 80));
        String subject = PricingService.pricingSubjectFor("张三", 42);
        PricingUnavailableException failure = assertThrows(PricingUnavailableException.class,
                () -> pricing.planPriceForClass(plan(100), "5类", subject));
        assertTrue(failure.getMessage().startsWith("参保人「张三」(id=42)："),
                "严格口径的报错必须说清是谁，否则运维拿到 409 也不知道去改谁：" + failure.getMessage());
    }

    // ---------- 展示口径 ----------

    @Test
    void displayModeDegradesInsteadOfThrowing() {
        // 列表/导出是管理员发现问题的入口：定不出价时回落基准价 + 给出文案，
        // 而不是 409 把整页打挂。
        PricingService pricing = new PricingService(new StubTierMapper().withTier(7, "1-3类", 80));

        PricingService.PriceOrError bad = pricing.planPriceForClassDisplay(plan(100), "5类");
        assertTrue(bad.failed(), "缺分档价时展示口径必须给出错误文案");
        assertEquals(100.0, bad.price(), "展示口径失败时价格回落基准价（仅供展示）");
        assertTrue(bad.error().contains("缺少分档价格"), bad.error());

        PricingService.PriceOrError good = pricing.planPriceForClassDisplay(plan(100), "1-3类");
        assertFalse(good.failed());
        assertEquals("", good.error());
        assertEquals(80.0, good.price());
    }

    @Test
    void errorOnlyEntryPointProducesNoPrice() {
        PricingService pricing = new PricingService(new StubTierMapper().withTier(7, "1-3类", 80));
        assertEquals("", pricing.planPriceClassError(plan(100), "1-3类"));
        assertTrue(pricing.planPriceClassError(plan(100), "5类").contains("缺少分档价格"));
    }

    // ---------- 词表不变量 ----------

    @Test
    void vocabularyInvariants() {
        assertEquals(List.of("1-3类", "4类", "5类", "超5类"), OccupationClass.PRICEABLE,
                "四个定价档位，顺序即风险递增顺序");
        assertFalse(OccupationClass.PRICEABLE.contains(OccupationClass.PENDING),
                "「待定」绝不能是定价档位——这个「不在」就是整件事的不变量");
        assertTrue(OccupationClass.ASSIGNABLE.containsAll(OccupationClass.PRICEABLE));
        assertTrue(OccupationClass.ASSIGNABLE.contains(OccupationClass.PENDING));
        assertFalse(OccupationClass.isPriceable("3类"), "'3类' 是已废弃的历史值，不在词表里");
        assertFalse(OccupationClass.isPriceable(null));
        assertTrue(OccupationClass.isPriceable(" 超5类 "));
    }
}
