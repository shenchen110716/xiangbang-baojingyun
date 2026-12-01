package com.xbb.baojing.insured;

import org.apache.ibatis.annotations.*;

import java.util.List;

@Mapper
public interface InsuredPersonMapper {
    String COLS = "id, enterprise_id as enterpriseId, name, phone, " +
            // story-p3b：明文列已 DROP，只剩两个派生列。
            "id_number_hash as idNumberHash, id_number_cipher as idNumberCipher, occupation, " +
            "occupation_class as occupationClass, position_id as positionId, status, policy_id as policyId, " +
            "insurer_flag_reason as insurerFlagReason, insurer_flagged_at as insurerFlaggedAt, insurer_flagged_by as insurerFlaggedBy, " +
            "created_at as createdAt";

    @Select("<script>SELECT " + COLS + " FROM insured_people WHERE 1=1 " +
            "<if test='enterpriseId != null'>AND enterprise_id = #{enterpriseId}</if> " +
            "<if test='q != null and q != \"\"'>AND (name LIKE CONCAT('%',#{q},'%') OR phone LIKE CONCAT('%',#{q},'%'))</if> " +
            "ORDER BY id DESC</script>")
    List<InsuredPerson> search(@Param("enterpriseId") Integer enterpriseId, @Param("q") String q);

    @Select("SELECT " + COLS + " FROM insured_people WHERE id = #{id}")
    InsuredPerson findById(Integer id);

    @Select("SELECT " + COLS + " FROM insured_people WHERE policy_id = #{policyId} ORDER BY id ASC")
    List<InsuredPerson> findByPolicy(Integer policyId);

    // story-p3b：查重按 hash 等值，调用方传 IdNumberCrypto.idHash(明文)。
    // 明文已不在库里，写 id_number = ? 只会得到一条永远查不中的条件——
    // 对查重来说"查不中"就是"放过重复"，比报错更糟。
    @Select("SELECT COUNT(*) FROM insured_people WHERE enterprise_id = #{enterpriseId} AND id_number_hash = #{idNumberHash} AND id != #{excludeId}")
    int countDuplicateIdNumber(@Param("enterpriseId") Integer enterpriseId, @Param("idNumberHash") String idNumberHash, @Param("excludeId") int excludeId);

    @Select("SELECT COUNT(*) FROM insured_people WHERE id_number_hash = #{idNumberHash}")
    int countByIdNumberGlobal(String idNumberHash);

    @Select("SELECT " + COLS + " FROM insured_people WHERE enterprise_id = #{enterpriseId} AND id_number_hash = #{idNumberHash}")
    InsuredPerson findByEnterpriseAndIdNumber(@Param("enterpriseId") Integer enterpriseId, @Param("idNumberHash") String idNumberHash);

    @Insert("INSERT INTO insured_people (enterprise_id, name, phone, id_number_hash, id_number_cipher, occupation, occupation_class, position_id, status, policy_id, created_at) " +
            "VALUES (#{enterpriseId}, #{name}, #{phone}, #{idNumberHash}, #{idNumberCipher}, #{occupation}, #{occupationClass}, #{positionId}, #{status}, #{policyId}, #{createdAt})")
    @Options(useGeneratedKeys = true, keyProperty = "id")
    int insert(InsuredPerson p);

    @Update("UPDATE insured_people SET name=#{name}, phone=#{phone}, id_number_hash=#{idNumberHash}, " +
            "id_number_cipher=#{idNumberCipher}, occupation=#{occupation}, " +
            "occupation_class=#{occupationClass}, position_id=#{positionId}, status=#{status}, policy_id=#{policyId} WHERE id=#{id}")
    int update(InsuredPerson p);

    @Select("SELECT COUNT(*) FROM insured_people WHERE enterprise_id = #{enterpriseId} AND status IN ('active','pending')")
    int countActiveOrPendingForEnterprise(Integer enterpriseId);

    // Mirrors PATCH /insured/{id}/insurer-flag (backend/routers/insured.py) —
    // the only insurer-facing write path onto this table; never touches status.
    @Update("UPDATE insured_people SET insurer_flag_reason=#{insurerFlagReason}, insurer_flagged_at=#{insurerFlaggedAt}, " +
            "insurer_flagged_by=#{insurerFlaggedBy} WHERE id=#{id}")
    int updateInsurerFlag(InsuredPerson p);
}
