package com.xbb.baojing.insured;

import com.fasterxml.jackson.annotation.JsonIgnore;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonUnwrapped;
import com.xbb.baojing.common.IdNumberCrypto;
import com.xbb.baojing.plan.PricingSnapshot;

import java.time.LocalDateTime;

public class InsuredPerson {
    private Integer id;
    private Integer enterpriseId;
    private String name;
    private String phone = "";
    // story-p3b：明文列已从 insured_people DROP，这里只持有两个派生列。
    // 读写都走下面的 setIdNumber / plainIdNumber，别直接碰这两个字段。
    private String idNumberHash = "";
    private String idNumberCipher = "";
    private String occupation = "";
    private String occupationClass = "3类";
    private Integer positionId;
    private String status = "pending";
    private Integer policyId;
    // 保司标注的异常原因/时间/操作人（2026-07-24 insurer-portal 员工参停保
    // 异常标注功能，PATCH /insured/{id}/insurer-flag）。空字符串表示未标注。
    // 只写这三个字段，参保状态本身不受影响——见 backend/models/insured.py。
    private String insurerFlagReason = "";
    private LocalDateTime insurerFlaggedAt;
    private Integer insurerFlaggedBy;
    private LocalDateTime createdAt;

    // response-only, joined
    private String enterpriseName;
    private String positionName;
    private String actualEmployerName;
    private Integer planId;
    private String planName;
    private String insurer;
    private String policyNo;
    private String policyStatus;
    private String effectiveMode = "";
    private String billingMode = "";
    // 生效时间/停保时间 — from the person's most recent PolicyMember row
    // (backend/services/policy_members.py's activate/terminate bridge),
    // not columns on insured_people itself.
    private LocalDateTime effectiveAt;
    private LocalDateTime terminatedAt;
    private PricingSnapshot pricing;
    /** 定价异常文案。空串 = 这一行的金额可信。对齐 Python 的 pricing_error：
     * 列表是管理员发现问题的入口，定不出价时标红这一行，而不是 409 打挂整页。 */
    private String pricingError = "";

    public Integer getId() { return id; }
    public void setId(Integer id) { this.id = id; }
    public Integer getEnterpriseId() { return enterpriseId; }
    public void setEnterpriseId(Integer v) { this.enterpriseId = v; }
    public String getName() { return name; }
    public void setName(String v) { this.name = v; }
    public String getPhone() { return phone; }
    public void setPhone(String v) { this.phone = v; }
    @JsonIgnore
    public String getIdNumberHash() { return idNumberHash; }
    public void setIdNumberHash(String v) { this.idNumberHash = v == null ? "" : v; }

    @JsonIgnore
    public String getIdNumberCipher() { return idNumberCipher; }
    public void setIdNumberCipher(String v) { this.idNumberCipher = v == null ? "" : v; }

    /**
     * 写入证件号：同时算 hash（查重用）与 cipher（展示用），对应 Python
     * _IdNumberAccessor.__set__（backend/models/insured.py）。空号把两列一起
     * 清空——否则「清掉证件号」会留下一个仍能被查重命中的孤儿 hash。
     */
    public void setIdNumber(String raw) {
        String value = IdNumberCrypto.normalise(raw);
        if (value.isEmpty()) {
            this.idNumberHash = "";
            this.idNumberCipher = "";
            return;
        }
        this.idNumberHash = IdNumberCrypto.idHash(value);
        this.idNumberCipher = IdNumberCrypto.encrypt(value);
    }

    /**
     * 解出全号，对应 Python InsuredPerson.decrypted_id_number()。
     *
     * <p>**刻意不叫 getIdNumber**：那个名字会被 Jackson 当成属性，把全号直接
     * 写进每一个 JSON 响应——security-audit M1 修的正是这个面（默认脱敏，
     * 全号只走受控导出）。要全号的调用方必须显式写出这个方法名，于是在
     * code review 里看得见。
     *
     * <p>密钥错配/密文损坏时返回空串而不抛：这是展示路径，一行坏数据不该
     * 让整张列表 500。与 Python 侧同语义（那边同时 logger.error）。
     */
    @JsonIgnore
    public String plainIdNumber() {
        if (idNumberCipher == null || idNumberCipher.isBlank()) return "";
        try {
            return IdNumberCrypto.decrypt(idNumberCipher);
        } catch (RuntimeException e) {
            return "";
        }
    }

    /** 默认对外形态：脱敏号（前 6 后 4）。全号请显式调 plainIdNumber()。 */
    @JsonProperty("idNumber")
    public String getIdNumberMasked() {
        return IdNumberCrypto.mask(plainIdNumber());
    }
    public String getOccupation() { return occupation; }
    public void setOccupation(String v) { this.occupation = v; }
    public String getOccupationClass() { return occupationClass; }
    public void setOccupationClass(String v) { this.occupationClass = v; }
    public Integer getPositionId() { return positionId; }
    public void setPositionId(Integer v) { this.positionId = v; }
    public String getStatus() { return status; }
    public void setStatus(String v) { this.status = v; }
    public Integer getPolicyId() { return policyId; }
    public void setPolicyId(Integer v) { this.policyId = v; }
    public String getInsurerFlagReason() { return insurerFlagReason; }
    public void setInsurerFlagReason(String v) { this.insurerFlagReason = v; }
    public LocalDateTime getInsurerFlaggedAt() { return insurerFlaggedAt; }
    public void setInsurerFlaggedAt(LocalDateTime v) { this.insurerFlaggedAt = v; }
    public Integer getInsurerFlaggedBy() { return insurerFlaggedBy; }
    public void setInsurerFlaggedBy(Integer v) { this.insurerFlaggedBy = v; }
    public LocalDateTime getCreatedAt() { return createdAt; }
    public void setCreatedAt(LocalDateTime v) { this.createdAt = v; }
    public String getEnterpriseName() { return enterpriseName; }
    public void setEnterpriseName(String v) { this.enterpriseName = v; }
    public String getPositionName() { return positionName; }
    public void setPositionName(String v) { this.positionName = v; }
    public String getActualEmployerName() { return actualEmployerName; }
    public void setActualEmployerName(String v) { this.actualEmployerName = v; }
    public Integer getPlanId() { return planId; }
    public void setPlanId(Integer v) { this.planId = v; }
    public String getPlanName() { return planName; }
    public void setPlanName(String v) { this.planName = v; }
    public String getInsurer() { return insurer; }
    public void setInsurer(String v) { this.insurer = v; }
    public String getPolicyNo() { return policyNo; }
    public void setPolicyNo(String v) { this.policyNo = v; }
    public String getPolicyStatus() { return policyStatus; }
    public void setPolicyStatus(String v) { this.policyStatus = v; }
    public String getEffectiveMode() { return effectiveMode; }
    public void setEffectiveMode(String v) { this.effectiveMode = v; }
    public String getBillingMode() { return billingMode; }
    public void setBillingMode(String v) { this.billingMode = v; }
    public LocalDateTime getEffectiveAt() { return effectiveAt; }
    public void setEffectiveAt(LocalDateTime v) { this.effectiveAt = v; }
    public LocalDateTime getTerminatedAt() { return terminatedAt; }
    public void setTerminatedAt(LocalDateTime v) { this.terminatedAt = v; }
    // @JsonUnwrapped inlines PricingSnapshot's fields directly into this
    // object's JSON — the frontend type is `InsuredPerson extends
    // Partial<PricingSnapshot>` (flat), matching Python's dict-spread
    // `{**serialize(x), **pricing_snapshot(...)}` exactly. Only set when
    // the person's position has a bound plan (mirrors the Python
    // conditional spread), otherwise omitted (null) as if absent.
    @JsonUnwrapped
    public PricingSnapshot getPricing() { return pricing; }
    public void setPricing(PricingSnapshot v) { this.pricing = v; }
    public String getPricingError() { return pricingError; }
    public void setPricingError(String v) { this.pricingError = v == null ? "" : v; }
}
