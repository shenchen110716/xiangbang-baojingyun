package com.xbb.baojing.plan;

import com.xbb.baojing.agent.AgentCommission;
import com.xbb.baojing.common.ApiException;
import com.xbb.baojing.common.OccupationClass;
import com.xbb.baojing.common.PricingUnavailableException;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.math.RoundingMode;

/** Ports backend/services/pricing.py 1:1 — the core pricing engine. Every
 * money figure is rounded to 2dp with the same "amount()" semantics as the
 * Python `round(value, 2)` helper. */
@Service
public class PricingService {
    private final PlanTierMapper planTierMapper;

    public PricingService(PlanTierMapper planTierMapper) { this.planTierMapper = planTierMapper; }

    public static double amount(double value) {
        return BigDecimal.valueOf(value).setScale(2, RoundingMode.HALF_UP).doubleValue();
    }

    /** {@link #priceOrError} 的返回：价格 + 错误文案。{@code error} 非空时
     * {@code price} 只是回落展示用的基准价，<b>不可</b>用于收钱、落库或对外发送。 */
    public record PriceOrError(double price, String error) {
        public boolean failed() { return !error.isEmpty(); }
    }

    /**
     * 决策表的唯一实现，逐行对齐 Python 的
     * {@code backend/services/pricing.py::_price_or_error}：
     *
     * <ol>
     *   <li>等级为空 / 是「待定」/ 不在四档词表里 → 报错（定不出价）</li>
     *   <li>查到该档生效分档价 → 用它，无错</li>
     *   <li>该产品<b>完全没配</b>分档价 → 基准价就是它的价，这是合法形态，不报错</li>
     *   <li>该产品配了分档价但<b>缺这一档</b> → 报错（这正是改动前被静默吞掉的那一行）</li>
     * </ol>
     *
     * <p>第 3、4 行的区分是整件事的要害：改动前只有「查不到就回落基准价」一条路，
     * 把「这个产品不分档」和「这个产品分档了、但偏偏缺这个人的档」当成同一件事，
     * 于是后者悄悄按基准价出账，价差没有任何人知道。
     */
    private PriceOrError priceOrError(InsurancePlan plan, String occupationClass) {
        double base = plan.getPrice();
        String value = OccupationClass.normalize(occupationClass);
        if (!OccupationClass.isPriceable(value)) {
            return new PriceOrError(base, "职业类别未确定（当前值：" + (value.isEmpty() ? "空" : value)
                    + "），无法按分档价定价，请先完成岗位定类");
        }
        PlanTier tier = planTierMapper.findActiveTier(plan.getId(), value);
        if (tier != null) return new PriceOrError(tier.getPrice(), "");
        if (planTierMapper.countActiveTiers(plan.getId()) == 0) {
            // 产品完全不分档：基准价就是它的价，合法形态，不报错。
            return new PriceOrError(base, "");
        }
        return new PriceOrError(base, "缺少分档价格：产品「" + plan.getName()
                + "」未配置「" + value + "」的生效分档价，请先补齐该档价格");
    }

    /** 定价报错文案的人员标识前缀，全仓唯一一份——对齐 Python 的
     * {@code pricing_subject_for_person}。严格档的调用点大多在「遍历全部参保人」的
     * 循环里，不带标识的 409 只说「有人定不出价」，不说是谁。
     *
     * <p>刻意收 name/id 两个标量而不是 {@code InsuredPerson}：那个类在
     * {@code insured} 包，定价引擎不该为了拼一句报错文案反向依赖它。 */
    public static String pricingSubjectFor(String personName, Integer personId) {
        return "参保人「" + personName + "」(id=" + personId + ")：";
    }

    /**
     * <b>严格口径</b>：价格会被持久化、用于结算、或对外发送时用这个。失败当场 409。
     *
     * <p>没有「查不到就回落基准价」的分支——那正是本次修掉的计费错误。
     * 409 而不是 400/422：请求本身合法，冲突在服务端的定价配置状态。
     *
     * @param subject 人员标识前缀，由 {@link #pricingSubjectFor} 生成。手里有人员的
     *                调用方必须传——否则运维拿到 409 也不知道该去改谁。
     */
    public double planPriceForClass(InsurancePlan plan, String occupationClass, String subject) {
        PriceOrError result = priceOrError(plan, occupationClass);
        if (result.failed()) {
            throw new PricingUnavailableException((subject == null ? "" : subject) + result.error());
        }
        return result.price();
    }

    /** 严格口径，调用方手里没有人员可标识时用。 */
    public double planPriceForClass(InsurancePlan plan, String occupationClass) {
        return planPriceForClass(plan, occupationClass, "");
    }

    /**
     * <b>展示口径</b>：返回 (价格, 错误文案)，失败时价格回落基准价、文案非空。
     *
     * <p>只许用在「管理员定位问题的入口」上：交互式列表（行上挂 pricing_error 标红）
     * 和带「定价异常」列的导出文件。<b>绝不包括</b>对保司发邮件/提交的那条路——
     * 错价发出去就撤不回来了，那里一律走严格口径。
     */
    public PriceOrError planPriceForClassDisplay(InsurancePlan plan, String occupationClass) {
        return priceOrError(plan, occupationClass);
    }

    /** 只要错误文案、不要价格。给「发送前整批预检」和「定类前置闸门」用：
     * 它们需要在不产生任何价格的前提下，提前知道这个人会不会炸。 */
    public String planPriceClassError(InsurancePlan plan, String occupationClass) {
        return priceOrError(plan, occupationClass).error();
    }

    public PricingSnapshot snapshot(InsurancePlan plan) {
        return snapshot(plan, null, null);
    }

    public PricingSnapshot snapshot(InsurancePlan plan, AgentCommission relation) {
        return snapshot(plan, relation, null);
    }

    public PricingSnapshot snapshot(InsurancePlan plan, AgentCommission relation, Double basePrice) {
        double insuranceBase = basePrice != null ? basePrice : plan.getPrice();
        double totalRate = plan.getCommissionRate();
        double totalCommission = insuranceBase * totalRate;
        double floor = insuranceBase - totalCommission;
        double profit = plan.getProfitAmount();
        double minimum = floor + profit;
        boolean priceMode = relation != null && (relation.getMode().equals("price") || relation.getMode().equals("markup"));
        double ratio = relation != null ? relation.getRate() : 0;
        double sale;
        double agentCommission;
        if (priceMode) {
            double configured = relation.getSalePrice();
            if (configured <= 0) configured = minimum + relation.getMarkupAmount();
            sale = Math.max(minimum, configured > 0 ? configured : minimum);
            agentCommission = Math.max(0, sale - minimum);
        } else {
            sale = minimum;
            agentCommission = insuranceBase * ratio;
        }

        PricingSnapshot s = new PricingSnapshot();
        s.setInsuranceBasePrice(amount(insuranceBase));
        s.setTotalCommissionRate(Math.round(totalRate * 1_000_000) / 1_000_000.0);
        s.setTotalCommissionAmount(amount(totalCommission));
        s.setPolicyFloorPrice(amount(floor));
        s.setInsurerSettlementPrice(amount(floor));
        s.setProfitAmount(amount(profit));
        s.setMinimumSalePrice(amount(minimum));
        s.setCommissionMode(priceMode ? "price" : "rebate");
        s.setAgentCommissionRate(priceMode ? 0 : Math.round(ratio * 1_000_000) / 1_000_000.0);
        s.setAgentCommissionAmount(amount(agentCommission));
        s.setSalePrice(amount(sale));
        s.setPlatformMarginAmount(priceMode ? amount(profit) : amount(Math.max(0, profit - agentCommission)));
        return s;
    }

    /** Ports validate_commission_price(): returns the resolved [mode, salePrice]. */
    public record ModeAndSale(String mode, double salePrice) {}

    public ModeAndSale validateCommissionPrice(String requestedMode, double rate, double requestedSalePrice, double markupAmount, InsurancePlan plan) {
        boolean priceMode = "price".equals(requestedMode) || "markup".equals(requestedMode);
        String mode = priceMode ? "price" : "rebate";
        double minimum = snapshot(plan).getMinimumSalePrice();
        if (!priceMode && rate > plan.getCommissionRate()) {
            throw ApiException.badRequest("业务员返佣比例不能超过产品总返佣比例");
        }
        double sale = requestedSalePrice;
        if (priceMode && sale <= 0) sale = minimum + markupAmount;
        if (priceMode && sale < minimum) {
            throw ApiException.badRequest(String.format("销售价格不能低于销售最低价 ¥%.2f", minimum));
        }
        return new ModeAndSale(mode, sale);
    }
}
