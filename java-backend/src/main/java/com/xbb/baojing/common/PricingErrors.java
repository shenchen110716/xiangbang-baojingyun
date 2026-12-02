package com.xbb.baojing.common;

/** 定价异常文案的分级出口 —— 镜像 backend/services/policies.py:157-181。
 *
 * <p>文案里嵌着「参保人「张三」(id=1)」是刻意的：不带标识的 409 让运维无从下手。
 * 代价是这段文字含被保险人姓名，只能给能修它的人（总后台）和这个人自己的单位看。
 *
 * <p>⚠️ 与 Python 的一处刻意偏差：Python 的 GET /dashboard 带
 * {@code require_role("admin","enterprise")}，所以那边直接把原文上浮就已经安全；
 * Java 的 {@code DashboardController.dashboard} 没有这道门禁（既存的 Java/Python
 * 口径差，不是本次引入的），业务员/保司登录后也能打到。所以 Java 这边一律过
 * 这个过滤器：admin 与本单位用户拿到的文案与 Python 完全一致，Python 根本不放进来的
 * 角色在 Java 这边拿到的是不含姓名的通用文案。只会更紧，不会更松。
 *
 * <p>这里不补 require_role：收紧 Java /dashboard 的可见范围是产品决策，须由人拍板。
 */
public final class PricingErrors {
    public static final String GENERIC = "该单位存在定价异常，账务数字暂不可用，请联系平台处理";

    private PricingErrors() {}

    public static String forViewer(String error, User user, Integer enterpriseId) {
        if (error == null || error.isEmpty()) return "";
        String role = user == null ? "" : user.getRole();
        if ("admin".equals(role)) return error;
        if ("enterprise".equals(role) && user.getEnterpriseId() != null
                && user.getEnterpriseId().equals(enterpriseId)) return error;
        return GENERIC;
    }
}
