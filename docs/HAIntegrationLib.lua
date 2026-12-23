-- Object Manager script note: HAIntegrationLib(address, diagnostics)
-- Add two parameters in this order: address (string), diagnostics (boolean).
-- address is HA's IPv4 address, e.g. "192.0.2.35".
-- diagnostics enables short Telnet receipts. Leave false for normal use.
-- Paste this body without a function wrapper. Call once from the CLU startup script.
-- HA.Get(alias) reads the state or attribute mapped to that alias in HA.
-- HA.Action(alias, ...) requests a configured HA script.
-- HA.RegisterEvent(id, event, slot, ...) sets an optional local boot default.
-- HA reads HAIntegrationLibVersion independently of the RCLU listener.
-- With diagnostics enabled, read HAIntegrationLibError after a failed startup.

if HA_RCLU then return end
local trace = diagnostics == true or diagnostics == 1
HAIntegrationLibError = nil
local function failed(reason)
    if trace then HAIntegrationLibError = reason end
    print("RCLU " .. reason)
end
if HA ~= nil then return failed("HA name already in use") end

local function parseIPv4(text)
    if type(text) ~= "string" or #text > 15 then return nil end
    local a, b, c, d = string.match(text, "^(%d+)%.(%d+)%.(%d+)%.(%d+)$")
    if not a then return nil end
    local ip = 0
    for _, part in ipairs({a, b, c, d}) do
        if #part > 1 and string.sub(part, 1, 1) == "0" then return nil end
        local n = tonumber(part)
        if n > 255 then return nil end
        -- Match a hexadecimal literal on both 32-bit and 64-bit Lua.
        ip = (ip << 8) | n
    end
    if ip ~= 0 and ip ~= 0xFFFFFFFF then return ip end
end

local ip = parseIPv4(address)
if not ip then return failed("invalid address") end
local ok, peer = pcall(function() return OBJECT:new(1, ip, "HA_RCLU") end)
if not ok or not peer then
    if not ok and string.find(tostring(peer), "Static object creation allowed during init only", 1, true) then
        failed("static peer requires init")
    else
        failed("peer creation failed")
    end
    return
end
HA_RCLU = peer
local busy = false
local registered = {}

local function name(value)
    return type(value) == "string" and #value <= 32 and
           string.match(value, "^[A-Za-z_][A-Za-z0-9_]*$")
end

local function scalar(value)
    if type(value) == "number" or type(value) == "boolean" then
        return tostring(value)
    end
    if type(value) == "string" and string.match(value, "^[A-Za-z0-9_.+-]+$") then
        return "s" .. value
    end
end

local function exchange(kind, message)
    if busy then return nil, "busy" end
    busy = true
    local sent, value = pcall(function() return peer:execute(0, message) end)
    busy = false
    if trace then
        local result = "error"
        if sent and type(value) == "boolean" then result = tostring(value) end
        if sent and type(value) == "number" then result = "number" end
        if sent and value == nil then result = "nil" end
        print("RCLU HA1 " .. kind .. " " .. result)
    end
    if not sent or value == "error" then return nil, "no reply" end
    if value == nil then return nil, "unavailable or rejected" end
    return value
end

local function request(body)
    local prefix = 'getVar("HA1|' .. body
    if #prefix > 94 then return nil, "message too long" end
    return exchange(string.sub(body, 1, 1), prefix .. string.rep("~", 94 - #prefix) .. '")')
end

local function get(alias, ...)
    if not name(alias) then return nil, "invalid alias" end
    if select("#", ...) > 0 then return nil, "use one alias per value" end
    local prefix = 'HA_' .. alias .. ':get(0'
    return exchange("R", prefix .. string.rep(" ", 95 - #prefix) .. ")")
end

local function action(alias, ...)
    if not name(alias) then return nil, "invalid alias" end
    local body = "A|" .. alias
    for i = 1, select("#", ...) do
        local value = scalar(select(i, ...))
        if not value then return nil, "invalid argument" end
        body = body .. "|" .. value
    end
    return request(body)
end

local active, pending, transaction = {}, nil, nil

local function index(value)
    return type(value) == "number" and value >= 0 and value <= 255 and value % 1 == 0
end

local function emit(object, entry)
    local body = "E|" .. entry.id .. "|" .. entry.event
    for i = 1, #entry.fields, 2 do
        local value = scalar(object:get(entry.fields[i+1]))
        if not value then return nil, "invalid value" end
        body = body .. "|" .. entry.fields[i] .. "|" .. value
    end
    return request(body)
end

-- Keep one callback per native slot. Only the active table controls forwarding.
local function bind(target, id, event, slot, ...)
    if not name(id) or not name(event) or not index(slot) then return nil, "invalid event" end
    local object = _G[id]
    if not object then return nil, "unknown object" end
    local count = select("#", ...)
    if count > 16 or count % 2 ~= 0 then return nil, "invalid fields" end
    local fields, seen = {...}, {}
    for i = 1, count, 2 do
        local field = fields[i]
        if not name(field) or seen[field] or not index(fields[i+1]) then
            return nil, "invalid field"
        end
        seen[field] = true
    end
    local key = id .. "|" .. slot
    if not registered[key] then
        local function handler()
            local entry = active[key]
            if not entry then return end
            local ok, accepted, reason = pcall(emit, object, entry)
            if not ok or not accepted then
                print("RCLU event " .. key .. " " .. (reason or "failed"))
            end
        end
        local ok, result = pcall(function() return object:add_event(slot, handler) end)
        if not ok or result == false then return nil, "registration failed" end
        registered[key] = true
    end
    target[key] = {id=id, event=event, fields=fields}
    return true
end

-- Optional local boot defaults, replaced by a complete HA subscription set.
local function registerEvent(...)
    if HAEventSyncState then return nil, "managed by HA" end
    return bind(active, ...)
end

-- The HA integration calls this global directly over the controller API.
HAEventSync = function(operation, token, ...)
    if not HAIntegrationLibVersion or type(token) ~= "string" or #token ~= 19 or
       not string.match(token, "^v1_[0-9a-f]+$") then return false end
    if operation == "begin" then
        pending, transaction = {}, token
        return true
    end
    if not pending or transaction ~= token then return false end
    if operation == "bind" then
        if bind(pending, ...) then return true end
        pending, transaction = nil, nil
        return false
    end
    if operation == "commit" then
        active, pending, transaction = pending, nil, nil
        HAEventSyncState = token
        return true
    end
    return false
end

if trace then
    pcall(function()
        peer:add_event(0, function() print("RCLU peer timeout") end)
    end)
end

HA = {
    Get = get,
    Action = action,
    RegisterEvent = registerEvent,
}

-- The commit marker is volatile. Publish the version only after all helpers exist.
HAEventSyncState = nil
HAIntegrationLibVersion = "0.1.0"
