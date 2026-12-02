package com.xbb.baojing.insured;

import com.xbb.baojing.agent.AgentCommissionMapper;
import com.xbb.baojing.common.PricingErrors;
import com.xbb.baojing.common.PricingUnavailableException;
import com.xbb.baojing.common.User;
import com.xbb.baojing.plan.InsurancePlan;
import com.xbb.baojing.plan.InsurancePlanMapper;
import com.xbb.baojing.plan.PlanTier;
import com.xbb.baojing.plan.PlanTierMapper;
import com.xbb.baojing.plan.PricingService;
import org.junit.jupiter.api.Test;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 钉死「一家企业定不出价，不能把整张首页/整份报表拖垮」。
 *
 * <p><b>这个测试存在的理由</b>：{@code planPriceForClass} 改成缺档就 409 之后，
 * 严格口径是对的——收钱的地方必须停。但首页总览和保费明细报表不是收钱的地方：
 * 它们一次要渲染几十家企业、几百个参保人，其中<em>任意一个人</em>的职业类别待定
 * 都会让整个接口 409，运营看到的是一张白屏，而不是「这一家有问题」。
 * Python 侧的做法是逐企业/逐行降级（{@code backend/services/policies.py:102}
 * 的 premium_account_view_or_error、{@code backend/routers/reports.py:55}
 * 的 _member_prices），本文件是它在 Java 侧的回归守卫。
 *
 * <p>红→绿自检方式：
 * <ul>
 *   <li>把 {@link PolicyPricingService#enterprisePricingError} 的 catch 去掉 →
 *       {@link #brokenEnterpriseIsLocalisedNotPropagated} 必须变红（异常冒出来）；</li>
 *   <li>把 {@link PolicyPricingService#pricingForDisplay} 里的
 *       {@code planPriceForClassDisplay} 换回严格的 {@code planPriceForClass} →
 *       {@link #displayPathFillsBasePriceAndNamesTheProblem} 必须变红；</li>
 *   <li>把 {@link PricingErrors#forViewer} 改成直接 return error →
 *       {@link #errorTextWithANameIsNotHandedToOutsiders} 必须变红。</li>
 * </ul>
 */
class PricingDegradationTest {

    private static final int PLAN_ID = 7;
    private static final int ENTERPRISE_ID = 42;

    private PlanTierMapper tierMapper;
    private InsurancePlanMapper planMapper;
    private AgentCommissionMapper commissionMapper;
    private InsuredPersonMapper personMapper;
    private PolicyMemberMapper memberMapper;
    private PricingService pricingService;
    private PolicyPricingService service;

    private InsurancePlan plan;

    private void wire() {
        tierMapper = mock(PlanTierMapper.class);
        planMapper = mock(InsurancePlanMapper.class);
        commissionMapper = mock(AgentCommissionMapper.class);
        personMapper = mock(InsuredPersonMapper.class);
        memberMapper = mock(PolicyMemberMapper.class);
        pricingService = new PricingService(tierMapper);
        service = new PolicyPricingService(planMapper, commissionMapper, personMapper, memberMapper, pricingService);

        plan = new InsurancePlan();
        plan.setId(PLAN_ID);
        plan.setName("雇主责任险A款");
        plan.setInsurer("某保险");
        plan.setPrice(100);
        plan.setBillingMode("monthly");
        when(planMapper.findById(PLAN_ID)).thenReturn(plan);
        when(commissionMapper.findActiveRelation(anyInt(), anyInt())).thenReturn(null);
        // 这个产品是分档的：有 4 类的档，所以「待定」不是「产品不分档」，是真的定不出价。
        PlanTier tier = new PlanTier();
        tier.setPlanId(PLAN_ID);
        tier.setOccupationClass("4类");
        tier.setPrice(180);
        tier.setStatus("active");
        when(tierMapper.countActiveTiers(PLAN_ID)).thenReturn(1);
        when(tierMapper.findActiveTier(PLAN_ID, "4类")).thenReturn(tier);
    }

    private Policy policy(int id) {
        Policy p = new Policy();
        p.setId(id);
        p.setEnterpriseId(ENTERPRISE_ID);
        p.setPlanId(PLAN_ID);
        p.setPremium(100);
        p.setStatus("active");
        return p;
    }

    /** 本月 1 号之前就生效、没停保的在保人，确保它一定进当月计费名单。 */
    private PolicyMember member(int policyId, int personId) {
        PolicyMember m = new PolicyMember();
        m.setPolicyId(policyId);
        m.setPersonId(personId);
        m.setEffectiveAt(LocalDate.now().withDayOfMonth(1).minusDays(5).atStartOfDay());
        m.setTerminatedAt(null);
        return m;
    }

    private InsuredPerson person(int id, String name, String occupationClass) {
        InsuredPerson p = new InsuredPerson();
        p.setId(id);
        p.setName(name);
        p.setOccupationClass(occupationClass);
        return p;
    }

    // ---------- enterprisePricingError：逐企业降级的探针 ----------

    @Test
    void healthyEnterpriseReportsNoError() {
        wire();
        Policy p = policy(1);
        when(memberMapper.findByPolicy(1)).thenReturn(List.of(member(1, 11)));
        when(personMapper.findById(11)).thenReturn(person(11, "张三", "4类"));

        assertEquals("", service.enterprisePricingError(List.of(p)),
                "全员都定得出价时不能报异常，否则这家企业会被无谓地从总览里摘掉");
        // calculatedPremium 返回的是当月按天折算后的金额，不是单价，所以这里不钉死数字
        // （「单价必须是分档价 180 而不是基准价 100」由 displayPathStaysSilentWhenPricingIsFine 钉死）。
        assertTrue(service.calculatedPremium(p) > 0, "正常路径要算得出钱来，而不是 0");
    }

    @Test
    void brokenEnterpriseIsLocalisedNotPropagated() {
        wire();
        Policy p = policy(1);
        when(memberMapper.findByPolicy(1)).thenReturn(List.of(member(1, 11)));
        when(personMapper.findById(11)).thenReturn(person(11, "张三", "待定"));

        // 严格口径确实会 409 —— 这正是首页需要被保护起来的东西。
        assertThrows(PricingUnavailableException.class, () -> service.calculatedPremium(p));

        String error = service.enterprisePricingError(List.of(p));
        assertFalse(error.isEmpty(), "探针必须把 409 收敛成一句话，而不是让它冒到整张首页上");
        assertTrue(error.contains("张三"), "运维要能从文案里直接看出是谁：" + error);
    }

    @Test
    void probeKeepsScanningPastTheHealthyPolicies() {
        wire();
        Policy good = policy(1);
        Policy bad = policy(2);
        when(memberMapper.findByPolicy(1)).thenReturn(List.of(member(1, 11)));
        when(memberMapper.findByPolicy(2)).thenReturn(List.of(member(2, 22)));
        when(personMapper.findById(11)).thenReturn(person(11, "张三", "4类"));
        when(personMapper.findById(22)).thenReturn(person(22, "李四", "待定"));

        String error = service.enterprisePricingError(List.of(good, bad));
        assertTrue(error.contains("李四"),
                "第一张保单正常不代表这家企业正常，探针必须把所有在保保单都过一遍：" + error);
    }

    @Test
    void probeSurfacesTheSameTextAStrictCallerWouldFailWith() {
        wire();
        Policy p = policy(1);
        when(memberMapper.findByPolicy(1)).thenReturn(List.of(member(1, 11)));
        when(personMapper.findById(11)).thenReturn(person(11, "张三", "待定"));

        PricingUnavailableException thrown =
                assertThrows(PricingUnavailableException.class, () -> service.calculatedPremium(p));
        assertEquals(thrown.getMessage(), service.enterprisePricingError(List.of(p)),
                "降级文案和 409 文案必须是同一句，否则同一个故障在两个页面上读起来像两件事");
    }

    @Test
    void probeIgnoresPoliciesWithNobodyOnThem() {
        wire();
        Policy p = policy(1);
        when(memberMapper.findByPolicy(1)).thenReturn(List.of());

        assertEquals("", service.enterprisePricingError(List.of(p)),
                "没人在保的保单没有职业类别可定，不该被报成定价异常");
    }

    // ---------- pricingForDisplay：逐行降级 ----------

    @Test
    void displayPathFillsBasePriceAndNamesTheProblem() {
        wire();
        Policy p = policy(1);
        InsuredPerson pending = person(11, "张三", "待定");

        PolicyPricingService.SnapshotOrError priced = service.pricingForDisplay(p, pending);
        assertNotNull(priced.snapshot(), "报表这一行还要渲染出来，不能因为定不出价就变成 null 行");
        assertFalse(priced.error().isEmpty(), "但必须把异常显式带出来，而不是静默按基准价充数");
        assertTrue(priced.error().contains("待定"), "文案要说清卡在哪：" + priced.error());
        // 逐行口径刻意不带姓名（与 Python 的 plan_price_for_class_display 一致）：
        // 这一行自己就有「被保险人」列，姓名不是这句话新带出来的，所以这条不需要再按人分级。
        assertFalse(priced.error().contains("张三"), priced.error());
    }

    @Test
    void displayPathStaysSilentWhenPricingIsFine() {
        wire();
        Policy p = policy(1);
        PolicyPricingService.SnapshotOrError priced = service.pricingForDisplay(p, person(11, "张三", "4类"));

        assertEquals("", priced.error(), "正常的行不能带上空洞的「定价异常」字样");
        assertEquals(180.0, priced.snapshot().getSalePrice(), 0.001, "正常的行按分档价 180");
    }

    @Test
    void strictPathIsStillStrict() {
        wire();
        Policy p = policy(1);
        InsuredPerson pending = person(11, "张三", "待定");

        assertThrows(PricingUnavailableException.class, () -> service.pricingFor(p, pending),
                "收钱口径不能跟着报表一起放松：pricingFor 必须照旧 409");
    }

    // ---------- PricingErrors：文案按看的人分级 ----------

    private static User userWith(String role, Integer enterpriseId) {
        User u = new User();          // Mockito 在 JDK 25 上动不了这个类，而它本来就是个 POJO
        u.setRole(role);
        u.setEnterpriseId(enterpriseId);
        return u;
    }

    private static final String RAW = "参保人「张三」(id=11)：职业类别未确定（当前值：待定），无法按分档价定价，请先完成岗位定类";

    @Test
    void adminSeesTheFullTextBecauseAdminIsWhoFixesIt() {
        assertEquals(RAW, PricingErrors.forViewer(RAW, userWith("admin", null), ENTERPRISE_ID));
    }

    @Test
    void theEnterpriseSeesItsOwnPeoplesNames() {
        assertEquals(RAW, PricingErrors.forViewer(RAW, userWith("enterprise", ENTERPRISE_ID), ENTERPRISE_ID));
    }

    @Test
    void errorTextWithANameIsNotHandedToOutsiders() {
        assertEquals(PricingErrors.GENERIC, PricingErrors.forViewer(RAW, userWith("enterprise", 999), ENTERPRISE_ID),
                "别家企业的管理员不该看到这家企业参保人的姓名");
        assertEquals(PricingErrors.GENERIC, PricingErrors.forViewer(RAW, userWith("salesperson", null), ENTERPRISE_ID),
                "业务员能打到 Java 的 /dashboard（Python 那边有 require_role 拦着），所以这里必须自己收掉姓名");
        assertEquals(PricingErrors.GENERIC, PricingErrors.forViewer(RAW, userWith("insurer", null), ENTERPRISE_ID));
        assertEquals(PricingErrors.GENERIC, PricingErrors.forViewer(RAW, null, ENTERPRISE_ID));
    }

    @Test
    void healthyEnterpriseGetsNoTextAtAll() {
        assertEquals("", PricingErrors.forViewer("", userWith("salesperson", null), ENTERPRISE_ID),
                "没有异常的企业不能被挂上一句通用告警");
        assertEquals("", PricingErrors.forViewer(null, userWith("admin", null), ENTERPRISE_ID));
    }
}
